"""专项未读清时留存可复核的局部观察，不让一句自由文本改写已核实的结论。"""
from . import field_route
from .image_evidence import _open_image, candidate_regions, image_review_content, normalized_box, same_subject
from .observed_risks import finding
from .visual_claims import COVER, MOUNT, PANEL, PRESSURE, SITE_SIGN

TEXT = dict(type="string")


def read(model, image, views, prompt, **choices):
    windows = []
    content = image_review_content(image, "首图看位置，局部看细节。", views=views,
                                   close_up=True, ordered=True, shown=windows)
    options = "；".join(key + "：" + " / ".join(values) for key, values in choices.items())
    content.append(dict(type="text", text=prompt + options +
                        "。先按画面选最接近的状态。scene简述现场，basis用一句话解释所选状态，"
                        "说出对应视觉特征，不重复描述，不猜模糊文字。"))
    fields = {k: dict(type="string", enum=v) for k, v in choices.items()}
    data, call = field_route.ask(model, content, "field_note",
                                 field_route.schema(**fields, scene=TEXT, basis=TEXT))
    call.update(windows=windows, views=views, reading=data)
    return data, call


def sentence(value):
    return value.strip().rstrip("。") + "。" if isinstance(value, str) and value.strip() else ""


def add_clue(review, label, text, box, action):
    if not any(c["label"] == label for c in review.get("spatialRisks", [])):
        clue = finding(label, text, box, "field", "detail")
        clue["action"] = action
        review.setdefault("spatialRisks", []).append(clue)


def small_detector(model, image, detections, plan):
    box = normalized_box(detections.get("subjectBox"))
    if not box or {item["label"] for item in plan} != {COVER, MOUNT}:
        return
    im = _open_image(image)
    if im is None or max((box[2]-box[0])*im.width, (box[3]-box[1])*im.height) >= 48:
        return
    # 极小目标用已定位的坐标，不要求模型重复生成框和嵌套证据链。
    data, call = read(model, image, [dict(name="顶棚目标", bbox=box)],
                      "沿接线管看末端目标。区分探测器和灯具；描述安装位置、周边有无遮挡、"
                      "外壳及与顶面的关系。看不清进烟孔不妨碍说明外部状况。"
                      "scene中写明安装和周边遮挡情况，cover只指施工防尘罩。",
                      object=["探测器", "其他", "不清"], cover=["疑似有罩", "未见罩", "不清"],
                      mount=["疑似脱离", "贴顶", "不清"])
    if data["object"] != "探测器" or not sentence(data["scene"]):
        return
    review = dict(observations=[dict(id="detail", bbox=box, kind="visual", text=data["scene"])],
                  fieldScene=sentence(data["scene"]), fieldBasis=sentence(data["basis"]),
                  captureContext="onsite", scopeComplete=False, fieldCalls=[call],
                  checks=[dict(label=p["label"], state="uncertain", evidence_ids=[]) for p in plan])
    if data["cover"] == "疑似有罩":
        add_clue(review, COVER, "疑似仍有防尘罩", box, "请近拍罩沿和进烟孔。")
    if data["mount"] == "疑似脱离":
        add_clue(review, MOUNT, "底座疑似脱离顶面", box, "请侧拍底座与安装面。")
    return review


def supplement(model, image, branch, detections, review, usage):
    if review.get("captureContext") == "product" or review.get("labels"):
        return
    pending = review.get("uncertain", [])
    regions = candidate_regions(detections, limit=None)
    anchor = normalized_box(detections.get("subjectBox"))

    def parts(*names):
        return [r for r in regions if r["name"].split("/")[-1] in names and
                (not anchor or same_subject(r["bbox"], anchor))]

    risk = None
    if branch == "fire_extinguisher" and PRESSURE in pending:
        dials = parts("压力指示器")
        if len(dials) != 1 or (not anchor and len(parts("瓶体")) > 1):
            return
        data, call = read(model, image, dials,
                          "读灭火器压力表。先看轴心，再找伸向外圈的细长针尖，不要看短尾或色带面积。"
                          "tip按针尖更接近哪种颜色选择，模糊但有方向也可报倾向，无法追踪时才选不清。"
                          "scene描述表盘和器身外观，basis说明针尖方向和所在色带。",
                          tip=["偏红区", "偏黄区", "偏绿区", "不清"])
        if data["tip"] in ("偏红区", "偏黄区"):
            risk = (PRESSURE, "压力表指针疑似" + data["tip"], dials[0]["bbox"], "请正对表盘核实针尖所在色区。")
    elif branch == "water_pump_connector" and SITE_SIGN in pending and not review.get("signDetail"):
        plates = [p for p in parts("铭牌") if p["name"].startswith("消防水泵接合器/")]
        if not plates:
            return
        # 先选边界完整的牌面。画外、反光、字小均不是缺项依据。
        plate = max(plates, key=lambda p: (min(*p["bbox"][:2], 1-p["bbox"][2], 1-p["bbox"][3]) > .01,
                                           p["confidence"]))
        data, call = read(model, image, [plate],
                          "先看局部图这一块标牌的布局。大图标居中、下方仅一条名称带，和小图标旁另有多行文字表格，"
                          "是哪一类？参数栏需有成排的文字行，边框、横线和图标不是文字。"
                          "根据布局说明该牌能否核对供水系统、供水范围和额定压力，分清未列出与文字模糊。",
                          layout=["完整牌仅图标名称", "有参数栏", "牌面不全或不清"])
        x, y, r, b = plate["bbox"]
        if data["layout"] == "完整牌仅图标名称" and min(x, y, 1-r, 1-b) > .01:
            risk = ("水泵接合器标牌信息不全", "该标牌疑似缺少供水系统、供水范围或额定压力信息",
                    plate["bbox"], "请核对该接合器的标牌及附近是否另有供水参数标志。")
    elif branch == "fire_alarm_controller" and PANEL in pending and not review.get("panelReview"):
        views = parts("报警控制器显示器", "报警控制器指示灯")[:2]
        if not views:
            return
        data, call = read(model, image, views, "查看屏幕是否有内容、哪些灯有发光点，区分亮灯与按键颜色。"
                          "说明有无通电迹象，不据此推断功能正常或自动模式。")
    elif branch == "water_supply" and review.get("supplySite") in ("outdoor", "roof"):
        data, call = read(model, image, parts("管网蝶阀", "管网闸阀")[:2],
                          "结合设备比例、底部接管与泵电机，辨别供水管路旁有无气压水罐、稳压泵。"
                          "描述形态与连接关系，避免把罐体认成灭火器。阀位另行核对。")
    else:
        return
    for k, v in call["usage"].items():
        if isinstance(v, (int, float)):
            usage[k] = usage.get(k, 0) + v
    review.setdefault("fieldCalls", []).append(call)
    scene, basis = sentence(data["scene"]), sentence(data["basis"])
    if scene and not (branch == "fire_extinguisher" and data.get("tip") == "不清"):
        review["fieldScene"], review["fieldBasis"] = scene, basis
        review["observations"].append(dict(id="detail", kind="visual", text=scene,
                                           bbox=call["views"][0]["bbox"] if call["views"] else [0, 0, 1, 1]))
        if risk and basis:
            add_clue(review, *risk)
