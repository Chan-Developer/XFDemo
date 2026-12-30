"""V15：限定原有路由可选任务，给湿式报警阀返回逐实例读数。"""
import base64
from collections import Counter
import hashlib
import json
from math import ceil
import os
from time import perf_counter
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from backend.config.paths import ARTIFACT_ROOT

from .availability import ComponentError, invoke_required
from .ceiling_focus import is_local_q4
from .component_catalog import BY_NAME, REVIEW_MIN
from .facility_checks import EXTENDED_TYPES
from .image_evidence import (_open_image, candidate_regions, contains_detail, crop_window, detail_content,
                             image_review_content, owns_region, review_box, same_subject, unique_owner)
from .utils import strip_reasoning
from .observed_risks import finding
from .valve_context import MAIN, BRANCH, PREFIX, ROLES, PARTS
from . import valve_localization

# 任务 UUID 是后端注册表的稳定键，与每次上传的作业 ID 分开。
KEY = "wet_alarm_valve"
SCOPES = {**EXTENDED_TYPES, "fire_extinguisher": "灭火器", "indoor_hydrant": "室内消火栓箱内",
          "outdoor_hydrant": "室外消火栓", "hydrant_case": "室内消火栓箱体外观",
          "unknown": "无可辨认的消防设施"}
TASKS = {str(uuid5(NAMESPACE_URL, "xf-inspection/task/" + key)): key for key in SCOPES}
BRANCHES = {"hydrant_case": "indoor_hydrant"}
PIPES = ("管网蝶阀", "管网闸阀", "管网球阀")


def enabled(model):
    return os.getenv("XF_V15_FIELD_ROUTE") == "1" and is_local_q4(model)


def schema(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def ask(model, content, name, fields):
    def distinct(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("重复的任务或组件编号")
        return obj

    start = perf_counter()
    fmt = dict(type="json_schema", json_schema=dict(name=name, strict=True, schema=fields))
    result = invoke_required(model, [{"role": "user", "content": content}], response_format=fmt)
    try:
        value = json.loads(strip_reasoning(result.content), object_pairs_hook=distinct)
        if not isinstance(value, dict) or set(value) != set(fields["properties"]):
            raise ValueError
    except ValueError as exc:
        raise ComponentError("专项任务返回格式错误，请重新检测") from exc
    return value, dict(seconds=round(perf_counter()-start, 3), usage=result.usage or {})


def merge_call(call, second):
    call["seconds"] = round(call["seconds"] + second["seconds"], 3)
    for key, value in second["usage"].items():
        if isinstance(value, (int, float)):
            call["usage"][key] = call["usage"].get(key, 0) + value


def task_grounding(branch, regions):
    """任务只选类别。在该类别中绑定唯一整机，不能把压力表、阀柄等局部当作整机。"""
    titles = {
        "indoor_hydrant": {"箱体"}, "outdoor_hydrant": {"室外栓体"},
        "fire_extinguisher": {"瓶体"}, "water_pump_connector": {"接合器本体"},
        "fire_alarm_controller": {"火灾报警控制器"}, "fire_door": {"门框"},
        "wet_alarm_valve": {"湿式报警阀组"}, "fire_detector": {"点型火灾探测器"},
        "sprinkler": {"下垂型喷头", "直立型喷头"},
        "emergency_lighting": {"出口标志灯", "方向标志灯", "应急照明灯"},
    }.get(branch, ())
    targets = [r for r in regions if not r.get("reviewOnly") and (part := BY_NAME.get(r["name"]))
               and part.branch == branch and part.title in titles]
    if len(targets) != 1 or targets[0]["confidence"] < REVIEW_MIN:
        return {}
    target = targets[0]
    # 瓶体框常在瓶肩截止。不能把框外压把、保险销或压力表从原图专项里裁掉。
    if branch == "fire_extinguisher" and any(
            r["name"].startswith("灭火器/") and not contains_detail(r["bbox"], target["bbox"])
            for r in regions):
        return {}
    return {"bbox": target["bbox"], "source": "unique_component", "component": target["name"]}


def select(model, image, regions):
    options = {uid: SCOPES[key] for uid, key in TASKS.items()}
    boxes = [[r["name"], round(r["confidence"], 2), r["bbox"],
              "仅供回看" if r.get("reviewOnly") or r["confidence"] < REVIEW_MIN else "候选"] for r in regions]
    prompt = ("根据全图与组件候选选一个主检查任务，只返回所选task_id。框可能误检或漏检，"
              "局部特写也可识别。湿式报警阀组优先于附属管网；泵柜、泵体和供水管网选消防供水设施。"
              "非现场示意图、产品图或图中无可辨认设施时选无可辨认的消防设施。"
              "不判断隐患。\n任务表：" + json.dumps(options, ensure_ascii=False)
              + "\n组件、置信度、归一化位置、用途（仅供回看不能单独定类）：" + json.dumps(boxes, ensure_ascii=False))
    content = [dict(type="image_url", image_url=dict(url=image)), dict(type="text", text=prompt)]
    obj, call = ask(model, content, "select_task", schema(task_id=dict(type="string", enum=list(TASKS))))
    uid = obj["task_id"]
    if not isinstance(uid, str) or uid not in TASKS:
        raise ComponentError("未匹配到已注册的检测任务，请重新检测")
    if TASKS[uid] == "unknown" and (im := _open_image(image)) is not None:
        # 空路由只补看一次原图，不重复提示可能把注意力引向背景的候选框。
        if max(im.size) < 1120:
            im = im.resize(tuple(max(1, round(x*1120/max(im.size))) for x in im.size))
        retry = ("回看现场的小设备，检查顶棚明管末端、墙面、门旁等位置。区分圆灯与带开孔的探测器，"
                 "区分门和墙上的报警显示盘、手报、警铃组合（选火灾报警控制器专项）。"
                 "也可选其他任务。只按画面选，找不到仍选无可辨认。box为目标的千分制左上右下坐标，"
                 "没有目标填空数组。任务表：" + json.dumps(options, ensure_ascii=False))
        obj, second = ask(model, detail_content(im, retry), "locate_task",
                          schema(task_id=dict(type="string", enum=list(TASKS)),
                                 box=dict(type="array", items=dict(type="integer"), maxItems=4)))
        uid = obj["task_id"]
        if not isinstance(uid, str) or uid not in TASKS:
            raise ComponentError("未匹配到已注册的检测任务，请重新检测")
        merge_call(call, second)
        if TASKS[uid] != "unknown" and (box := review_box(obj["box"], "norm1000")):
            call["grounding"] = dict(bbox=box, source="visual_retry")
    return TASKS[uid], dict(call, taskId=uid)


def model_reports():
    return False


def valve_evidence():
    # 在 V15.5 整组读图上独立验收，不混用旧的逐阀自由文本实验。
    return os.getenv("XF_V156_VALVE_EVIDENCE") == "1" and not model_reports()


class InvalidResponse(ComponentError):
    """格式错误可请求模型修正；网络或推理服务故障不能当作读图结果。"""


def _ask_valve(model, content, name, fields):
    def distinct(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("重复的任务或组件编号")
        return obj

    start = perf_counter()
    fmt = dict(type="json_schema", json_schema=dict(name=name, strict=True, schema=fields))
    result = invoke_required(model, [{"role": "user", "content": content}], response_format=fmt)
    try:
        value = json.loads(strip_reasoning(result.content), object_pairs_hook=distinct)
        if not isinstance(value, dict) or set(value) != set(fields["properties"]):
            raise ValueError
        for key, spec in fields["properties"].items():
            if spec["type"] == "string" and not isinstance(value[key], str):
                raise ValueError
            if "enum" in spec and value[key] not in spec["enum"]:
                raise ValueError
    except ValueError as exc:
        raise InvalidResponse("专项任务返回格式错误，请重新检测") from exc
    return value, dict(seconds=round(perf_counter()-start, 3), usage=result.usage or {})


CORE = "湿式报警阀"
VALVES = ROLES + PIPES
TARGETS = ROLES + ("报警管路",) + PIPES
AXES = {"管横柄横", "管竖柄竖", "管横柄竖", "管竖柄横"}
DIRECTIONS = AXES | {"开位指示", "关位指示"}
OPEN_CUES = {"管竖柄竖", "管横柄横", "管柄同向", "开位指示", "开启迹象"}

STATUS = {
    "管柄同向": "手柄与接管大致同向，有开启迹象",
    "管柄横跨": "手柄横跨接管，疑似关闭",
    "管横柄横": "所接管道和长柄均为横向，有开启迹象",
    "管竖柄竖": "所接管道和长柄均为竖向，有开启迹象",
    "管横柄竖": "所接管道为横向、长柄为竖向，疑似关闭",
    "管竖柄横": "所接管道为竖向、长柄为横向，疑似关闭",
    "开启迹象": "有开启迹象",
    "疑似关闭": "疑似关闭",
    "开位指示": "可读到开位指示",
    "关位指示": "可读到关位指示",
    "读数冲突": "两次阀位读数相反，实际开度需现场核实",
    "手轮": "可见手轮，未读到开度",
    "齿轮箱": "可见齿轮箱，未读到开度",
    "柄端朝镜头疑闭": "手柄朝向镜头，与接管疑似横交，有关闭迹象",
    "模块亮灯": "旁的模块指示灯亮",
    "可见": "可见",
}


def _group_targets(parts, cores, groups):
    """按阀体从左到右编号。主阀可在组框上下方，支管件必须属于唯一组框。"""
    cores = sorted(cores, key=lambda p: p["bbox"][0])
    anchors = [unique_owner(p["bbox"], groups) for p in cores]
    if None in anchors or len(set(anchors)) != len(cores):
        return []
    axes = [(p["bbox"][0] + p["bbox"][2]) / 2 for p in cores]
    members = [[] for _ in cores]
    for part in parts:
        if part["name"] in ROLES[:2]:
            x, _, r, _ = part["bbox"]
            # 手轮偏在一侧时，阀框中心会偏移。只绑定框内唯一穿过的立管轴线。
            hits = [i for i, axis in enumerate(axes) if x <= axis <= r]
            owner = hits[0] if len(hits) == 1 else None
        else:
            idx = unique_owner(part["bbox"], groups)
            owner = anchors.index(idx) if idx in anchors else None
        if owner is not None:
            members[owner].append(part)
    result = []
    for number, batch in enumerate(members, 1):
        selected = _select_group(batch, native=True)
        if not selected:
            return []
        result.extend(dict(p, group=number, id=f"G{number}{p['id']}") for p in selected)
    return result


def single_group(detections):
    """只让归属唯一的实例进入各组，不能区分时沿用原专项检查。"""
    native = model_reports() or valve_evidence()
    rows = candidate_regions(detections, limit=None if native else 64)
    parts = []
    for row in rows:
        name = row["name"]
        short = name.split("/")[-1]
        if name.startswith(PREFIX) and short in PARTS + TARGETS:
            parts.append({**row, "name": short})
        elif name.startswith("消防供水设施/") and short in PIPES:
            parts.append({**row, "name": short})
        elif not native and row["confidence"] >= .65 and name not in (PREFIX[:-1], "湿式自动喷水灭火系统/配水管道"):
            return []
    core = [p for p in parts if p["name"] == CORE]
    groups = [r["bbox"] for r in rows if r["name"] == PREFIX[:-1]]
    if native and len(core) == 1 and len(groups) > 1:
        # 同一阀体的重叠组框可能分别罩住警铃和立管。只有分离的组才单独划界。
        anchors = [g for g in groups if owns_region(core[0]["bbox"], g)]
        separate = [g for g in groups if all(g[2] <= x or g[0] >= r or g[3] <= y or g[1] >= b
                                             for x, y, r, b in anchors)]
        if not anchors and valve_evidence():
            return []
        if anchors and separate:
            parts = [dict(p, partialGroup=True) for p in parts
                     if any(owns_region(p["bbox"], g) for g in anchors)]
    # 相邻残组不能阻止完整组读数。只在组框横向分离且仅有一只未截断阀体时绑定。
    if len(core) > 1:
        whole = [p for p in core if p["bbox"][0] > .01 and p["bbox"][2] < .99]
        if valve_evidence() and len(whole) == len(core):
            return _group_targets(parts, core, groups)
        if len(whole) != 1:
            return []
        left, _, right, _ = whole[0]["bbox"]
        owners = [g for g in groups if g[0] <= left and right <= g[2]]
        if len(owners) != 1:
            return []
        x, _, r, _ = owners[0]
        if any(g != owners[0] and g[0] < r and g[2] > x for g in groups):
            return []
        if any(p != whole[0] and p["bbox"][0] < r and p["bbox"][2] > x for p in core):
            return []
        parts = [dict(p, partialGroup=True) for p in parts if x <= (p["bbox"][0]+p["bbox"][2])/2 <= r
                 and (p["name"] not in ROLES[:2] or (p["bbox"][0] < right and p["bbox"][2] > left))]
        core = whole
    return _select_group(parts, native=native)


def _select_group(parts, *, native):
    core = [p for p in parts if p["name"] == CORE]
    if len(core) != 1 or core[0]["confidence"] < .8:
        return []
    # 不同类别候选若实际为同一小目标，不允许一处证据被计为两个部件。
    selected = []
    disputed = set()
    for p in sorted(parts, key=lambda r: (r["name"] == "报警管路", -r["confidence"])):
        box = p["bbox"]
        duplicate = next((q for q in selected if same_subject(box, q["bbox"])
                          and same_subject(q["bbox"], box)), None)
        if duplicate:
            if (valve_evidence() and p["name"] in ROLES and duplicate["name"] in ROLES
                    and p["name"] != duplicate["name"]):
                disputed.update((p["name"], duplicate["name"]))
            continue
        selected.append(p)
    if not any(p["name"] == CORE for p in selected):
        return []
    # 角色有歧义时只略过该角色，不把明确的出口、压力开关一并取消。
    counts = Counter(p["name"] for p in (selected if native else parts))
    ambiguous = disputed | {role for role in ROLES if counts[role] > 1}
    if ambiguous:
        if not native:
            return []
        selected = [dict(p, partialGroup=True) for p in selected if p["name"] not in ambiguous
                    and not (ROLES[2] in ambiguous and p["name"] == "报警管路")]
    # 小阀与所在的管线不重复出题。
    if any(p["name"] == ROLES[2] for p in selected):
        selected = [p for p in selected if p["name"] != "报警管路"]
    supporting = {p["name"] for p in (selected if native else parts) if p["confidence"] >= .60 and
                  p["name"] in ("压力开关", "延迟器", "水力警铃", "报警管路") + ROLES}
    if len(supporting) < 2 and not (native and supporting.intersection(ROLES + ("压力开关",))):
        return []
    return [{**r, "id": f"T{i}"} for i, r in enumerate(selected, 1)]


def _valve_window(part, targets, size):
    """保留目标框；留出接管和柄端，只收窄面向相邻阀的留白。"""
    name, box = part["name"], part["bbox"]
    if name not in VALVES and name != "压力开关":
        return None
    spans = [(box[i+2] - box[i]) * size[i] for i in (0, 1)]
    if name in PIPES or name == ROLES[2]:
        # 管网小阀也需要支管阀的接管上下文，不能仅留通用的 8 像素。
        pad = [max(8, round(.65 * max(spans)))] * 2
    else:
        scale = 1.5 if name == "压力开关" else .22
        pad = [8 + round(scale * span) for span in spans]
    window = [max(0, int(box[i] * size[i]) - pad[i]) for i in (0, 1)]
    window += [min(size[i], ceil(box[i+2] * size[i]) + pad[i]) for i in (0, 1)]
    if name == "压力开关":
        return window
    for other in targets:
        peer = other["bbox"]
        if other["name"] not in VALVES or peer == box:
            continue
        # 斜邻、大小悬殊时按框间距选分界方向，而不是比较两个中心点。
        gaps = [max(peer[i] - box[i+2], box[i] - peer[i+2]) * size[i] for i in (0, 1)]
        axis = 0 if gaps[0] > gaps[1] else 1
        if peer[axis] >= box[axis] and peer[axis+2] >= box[axis+2]:
            edge = max(box[axis+2], peer[axis]) * size[axis]
            window[axis+2] = min(window[axis+2], ceil(edge) + 8)
        elif peer[axis] <= box[axis] and peer[axis+2] <= box[axis+2]:
            edge = min(box[axis], peer[axis+2]) * size[axis]
            window[axis] = max(window[axis], int(edge) - 8)
    return window


def _observation_prompt(parts):
    lines = ["湿式报警阀组。全景看连接，局部看细节。按编号记录现场所见。"]
    if any(name in VALVES for name in parts):
        from .field_knowledge import VALVE_POSITION
        lines.extend([
            "_basis 简述该阀能看清的细节，例如接管走向、从转轴到柄端的走向，或开度窗显示什么。",
            VALVE_POSITION,
            "开位指示、关位指示指实际读到的阀位指示。_plate 单独抄录该阀挂牌。",
        ])
    if "报警管路" in parts:
        lines.append("报警管路的 _basis 只描述支管上可辨认的连接和构件。")
    if "压力开关" in parts:
        lines.append("留意压力开关旁信号模块的发光点，区分亮灯与红色外壳。")
    return "\n".join(lines)


def _read_batch(model, image, batch, plan, views, *, native, size=None):
    # 观察与读数由同一个目标、同一次读图给出；挂牌和实际位置分开。
    fields, questions = {}, []
    linked = valve_evidence()
    for p in batch:
        name, ref = p["name"], p["id"]
        options = ["可见", "不清", "非目标"]
        if native and name in TARGETS:
            # 观察是自由文本，状态用于汇总；斜拍也不必先选横、竖两个坐标轴。
            fields[ref + "_basis"] = dict(type="string")
            questions.append(f"{ref}_basis：{name}局部所见")
            if name in VALVES:
                options = ["开启迹象", "疑似关闭", "开位指示", "关位指示", "手轮"] + options
        elif linked and name in VALVES:
            options = ["管柄同向", "管柄横跨", "柄端朝镜头疑闭", "手轮", "齿轮箱",
                       "开位指示", "关位指示"] + options
        elif not linked and name in TARGETS:
            options = sorted(DIRECTIONS) + ["手轮"] + options
        elif name == "压力开关":
            options.insert(0, "模块亮灯")
        fields[ref] = dict(type="string", enum=options)
        questions.append(f"{ref} {name} {p['bbox']}：{' / '.join(options)}")
        if name in VALVES or (not native and not linked and name == "报警管路"):
            fields[ref + "_plate"] = dict(type="string", enum=["不清", "常开", "常闭"])
            questions.append(f"{ref}_plate：不清 / 常开 / 常闭")
    if native:
        prompt = _observation_prompt({p["name"] for p in batch})
    elif linked:
        prompt = (
            "看湿式报警阀组，按编号记录各自实际可见的情况。全景追管路，局部辨认操作件。"
            "每只阀只给一项观察，描述接管与这只阀手柄的相对姿态，与照片横竖无关。"
            "先找阀轴和从阀体两边直接接出的管段，留意弯头另一侧和旁边独立的操作件。"
            "沿管伸出的完整手柄选管柄同向，跨过管段选管柄横跨。"
            "侧向伸出的手柄可能正对镜头，只有端面和很短的柄身；若疑似横跨，选柄端朝镜头疑闭。"
            "手轮和齿轮箱按机构记录。开位指示、关位指示仅指开度窗或刻度指针的实际读数。"
            "_plate 单独抄录所属挂牌，不是实际阀位。压力开关旁的模块有发光点时选模块亮灯。"
        )
        prompt += valve_localization.main_locations(batch, size)
    else:
        prompt = (
            "湿式报警阀组现场读图。检查：" + "、".join(p["label"] for p in plan)
            + "。首图看连接，局部图看细节。逐编号从本行选一个值，返回一个JSON对象。\n"
            "阀门：沿同一阀体两端法兰找管段，从转轴沿细长操作柄追到自由端。横指左右、竖指上下。"
            "管和柄两者方向可见就选管×柄×，不要只选可见。短锁柄与长柄可呈叉形。"
            "手轮不读方向；仅刻度指针或开度窗可选开位指示、关位指示。"
            "长方形文字牌不是手柄。_plate只抄同一阀可读的‘常开’或‘常闭’，无牌或归属不明选不清。\n"
            "压力开关：同时看旁边的信号模块，有明亮发光点才选模块亮灯，红色外壳不是灯。"
            "确认部件但无更多细节选可见，遮挡或看不清选不清，认出是另一种物体才选非目标。")
    prompt += "\n" + "\n".join(questions)
    windows = []
    content = image_review_content(image, "首图为全景，下列局部按编号取自全景。", views=views,
                                   close_up=True, ordered=True, shown=windows, local_coordinates=native or linked)
    if len(windows) != len(views):
        raise ComponentError("阀门编号与局部图不一致")
    hint = batch[0].get("projection") if linked and len(batch) == 1 else None
    if hint and windows:
        local = valve_localization.local_projection(hint, batch[0], windows[0], size)
        prompt += local
    content.append(dict(type="text", text=prompt))
    data, call = _ask_valve(model, content, "valve_readings", schema(**fields))
    if hint and windows:
        call["geometry"] = dict(hint, sent=local)
    call["crops"] = [dict(id=v["name"].split()[0], window=w) for v, w in zip(views, windows)]
    return data, call


def _position_views(priority, size=None):
    # 在拆批前规划窗口，保留相邻阀的边界；不把相邻阀的局部图放进当前请求。
    views = {}
    for index, p in enumerate(priority):
        if index >= 6 and not (size and p["name"] in VALVES):
            continue
        box = p["bbox"]
        view = dict(name=p["id"] + " " + p["name"], bbox=box)
        if size:
            view["window"] = _valve_window(p, priority, size)
        elif p["name"] == "压力开关":
            x, y, r, b = box
            dx, dy = 1.5*(r-x), 1.5*(b-y)
            view["bbox"] = [max(0, x-dx), max(0, y-dy), min(1, r+dx), min(1, b+dy)]
        elif p.get("partialGroup") and p["name"] in ROLES:
            x, y, r, b = box
            dx, dy = (r-x)*.22, (b-y)*.22
            view.update(name=p["id"] + " 阀体与手柄",
                        bbox=[max(0, x-dx), max(0, y-dy), min(1, r+dx), min(1, b+dy)])
        views[p["id"]] = view
    return views


def _limit_neighbours(views, priority, size):
    """进出口沿用较宽的接管视野，有邻阀入镜时才收窄；不改检测框。"""
    width, height = size
    for p in priority:
        view = views.get(p["id"])
        if not view or p["name"] not in VALVES:
            continue
        if p["name"] in ROLES[:2] and not p.get("partialGroup"):
            view.pop("window", None)
        # 残缺组保留原取景，但仍检查实际送入模型的窗口。
        x, y, r, b = view.get("window") or crop_window(view, size, True)
        for other in priority:
            if other is p or other["name"] not in VALVES:
                continue
            a, top, c, bottom = other["bbox"]
            cx, cy = (a+c)*width/2, (top+bottom)*height/2
            if x <= cx < r and y <= cy < b:
                # 相交的框只裁外扩部分，绝不切掉目标框内的柄端。
                win = view.setdefault("window", _valve_window(p, priority, size))
                for i, centre in enumerate((cx, cy)):
                    if centre < int(p["bbox"][i]*size[i]):
                        win[i] = max(win[i], int(centre)+1)
                    elif centre >= ceil(p["bbox"][i+2]*size[i]):
                        win[i+2] = min(win[i+2], int(centre))


def read_positions(model, image, targets, plan):
    native = model_reports()
    priority = sorted(targets, key=lambda p: (p["name"] not in TARGETS + ("压力开关",), p["name"] != CORE))
    if not native and not valve_evidence():
        views = _position_views(priority)
        return _read_batch(model, image, priority, plan, list(views.values()), native=False)

    original = _open_image(image)
    if original is None:
        raise ComponentError("无法读取阀组原图，请重新上传图片")
    valves = [p for p in priority if p["name"] in VALVES]
    context = [p for p in priority if p["name"] not in VALVES]
    if native and len(valves) > 1:
        batches = [[v] for v in valves]
        if context:
            batches.append(context)
    elif native:
        batches = [valves + context if valves and valves[0] not in priority[:6] else priority]
    else:
        # 先按整组规划邻阀边界，再单独读小支管，避免拿主管手轮解释支管。
        priority = valves + context
        branches = [p for p in valves if p["name"] == ROLES[2]] if any(
            p["name"] == CORE for p in context) else []
        main = [p for p in valves if p not in branches]
        batches = [main[:6] + context] + [main[i:i+6] for i in range(6, len(main), 6)]
        batches.extend([p] for p in branches)
    views = _position_views(priority, original.size)
    if not native:
        _limit_neighbours(views, priority, original.size)
    data, call = {}, dict(seconds=0., usage={}, crops=[], batches=[], sourceSize=list(original.size))
    for batch in batches:
        ids = [p["id"] for p in batch]
        local = [views[ref] for ref in ids if ref in views]
        result, stats = _read_batch(model, image, batch, plan, local, native=native, size=original.size)
        # ask 按当前批的编号校验；所有批次成功后才把整组交给报告层。
        data.update(result)
        call["crops"].extend(stats.pop("crops"))
        # 按实际同批入模的编号留存首读，复核后的 fieldFacts 不覆盖它。
        if not native:
            stats["firstRead"] = dict(result)
        call["batches"].append(dict(ids=ids, **stats))
        merge_call(call, stats)
    # 触边只供回看，不代表部件一定残缺，也不参与判定。
    for crop in call["crops"]:
        crop["sourceEdges"] = [side for side, pos, edge in zip(
            ("left", "top", "right", "bottom"), crop["window"], (0, 0, *original.size)) if pos == edge]
    return data, call


def _verify_indicator(model, image, target, data, call):
    """直接开关位会改变明确标签。只对这种读数核实指示来源，不要求每只阀再读一遍。"""
    ref = target["id"]
    window = next((c["window"] for c in call["crops"] if c["id"] == ref), None)
    first = data[ref]
    # 缺少对应局部图，仍保留原来的方向线索。
    data[ref] = "疑似关闭" if first == "关位指示" else "开启迹象"
    record = dict(id=ref, first=first, window=window)
    call.setdefault("indicatorReviews", []).append(record)
    if not window:
        return
    original = _open_image(image)
    content = detail_content(original.crop(window), "核对图中" + target["name"] +
                             "自身的开度窗或刻度指针。只看可直接读取的指示，不用挂牌或长柄代替。")
    obj, stats = _ask_valve(model, content, "valve_indicator", schema(
        source=dict(type="string", enum=["开度窗", "刻度指针", "不清"]),
        position=dict(type="string", enum=["开位指示", "关位指示", "不清"])))
    merge_call(call, stats)
    record.update(raw=obj, seconds=stats["seconds"])
    if obj["source"] != "不清" and obj["position"] == first:
        data[ref] = first
    elif obj["source"] != "不清" and obj["position"] != "不清":
        data[ref] = "读数冲突"


def read(model, image, targets, plan):
    if not valve_evidence():
        return _read_primary(model, image, targets, plan)
    extra, audit = valve_localization.supplement(image, targets, VALVES)
    all_targets = targets + extra
    if len({p["id"] for p in all_targets}) != len(all_targets):
        raise ComponentError("阀组编号重复，请重新检测")
    started = perf_counter()
    hints = valve_localization.projections(image, all_targets)
    elapsed = round(perf_counter() - started, 3)

    def prepared(items):
        return [dict(p, projection=hints[p["id"]]) if p["id"] in hints else p for p in items]

    data, call = _read_primary(model, image, prepared(targets), plan)
    if hints:
        call["projectionSeconds"] = elapsed
    if audit is not None:
        call["branchReview"] = audit
    for part in extra:
        reading, stats = _read_group(model, image, prepared([part]), plan)
        merge_call(call, stats)
        audit["readings"].append(dict(target=part, raw=reading, call=stats))
        if reading[part["id"]] not in ("不清", "非目标"):
            targets.append(part)
            data.update(reading)
            call["crops"].extend(stats["crops"])
    return data, call


def _read_primary(model, image, targets, plan):
    if not any("group" in p for p in targets):
        return _read_group(model, image, targets, plan)
    data, call = {}, dict(seconds=0., usage={}, crops=[], groups=[])
    for number in sorted({p["group"] for p in targets}):
        group = [p for p in targets if p["group"] == number]
        result, stats = _read_group(model, image, group, plan)
        data.update(result)
        merge_call(call, stats)
        call["crops"].extend(stats["crops"])
        call["groups"].append(dict(group=number, **stats))
    return data, call


def _numbered_crops(image, views):
    """只发编号和局部图，不把首轮的文字、候选类别带入第二次观察。"""
    content = image_review_content(image, "", views=views, close_up=True, ordered=True)
    crops = [p for p in content if p["type"] == "image_url"][1:]
    if len(crops) != len(views):
        raise ComponentError("阀组局部图与编号不一致")
    prompt = []
    for view, crop in zip(views, crops):
        prompt.extend([dict(type="text", text=view["id"]), crop])
    return prompt


def _missing_part_views(detections, targets, data):
    """按组补看尚未证实的附件。首轮有框但未认出的实物复用原编号。"""
    rows = candidate_regions(detections, include_review=True, limit=None)
    groups = [r["bbox"] for r in rows if r["name"] == PREFIX[:-1] and not r.get("reviewOnly")]
    cores = [t for t in targets if t["name"] == CORE]
    owners = [unique_owner(t["bbox"], groups) for t in cores]
    seen = {(t.get("group"), t["name"]) for t in targets if data[t["id"]] not in ("不清", "非目标")}
    pending = [t for t in targets if data[t["id"]] in ("不清", "非目标")]
    candidates = [dict(r, name=r["name"][len(PREFIX):]) for r in rows
                  if r.get("reviewOnly") and r["name"].startswith(PREFIX)]
    views = []
    for row in pending + candidates:
        name = row["name"]
        if name not in PARTS or name == CORE:
            continue
        idx = unique_owner(row["bbox"], groups)
        if idx is None or owners.count(idx) != 1:
            continue
        core = cores[owners.index(idx)]
        key = core.get("group"), name
        if key in seen:
            continue
        if "id" in row:
            if row.get("group") != core.get("group"):
                continue
            view = row
        elif any(same_subject(row["bbox"], p["bbox"]) and
                 same_subject(p["bbox"], row["bbox"]) for p in targets + views):
            continue
        else:
            view = dict(row, id=f"{core['id']}P{len(views)+1}")
            if "group" in core:
                view["group"] = core["group"]
        seen.add(key)
        views.append(view)
    return views


def _part_references(model):
    """内部参照只发给本机专项模型，参照图没有现场编号，不参与判定或存档。"""
    root = ARTIFACT_ROOT / "valve_parts"
    if not (valve_evidence() and enabled(model) and root.is_dir()):
        return [], {}
    if urlsplit(getattr(model, "base_url", "")).hostname not in {"127.0.0.1", "::1", "localhost"}:
        return [], {}
    parts, digests = [], {}
    try:
        manifest = json.loads((root / "index.json").read_bytes())
        for name in PARTS:
            if name == CORE:
                continue
            data = (root / (name + ".jpg")).read_bytes()
            digests[name] = hashlib.sha256(data).hexdigest()
            if digests[name] != manifest[name]:
                raise ValueError(name)
            url = "data:image/jpeg;base64," + base64.b64encode(data).decode()
            parts.extend([dict(type="text", text="参照图：" + name), dict(type="image_url", image_url=dict(url=url))])
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise ComponentError("附件参照图库校验失败") from exc
    parts.append(dict(type="text", text="以上是其他现场的类别参照。以下才是待辨认的编号局部。"))
    return parts, digests


def _read_parts(model, image, batch, references, *, size=None):
    views = batch
    if size:
        views = [view for p in batch for view in (
            dict(p, id=p["id"] + " 周边"),
            dict(p, id=p["id"] + " 同一实物近景", window=valve_localization.detail_window(p["bbox"], size)))]
    prompt = references + _numbered_crops(image, views)
    choices = [p for p in PARTS if p != CORE] + ["其他", "不清"]
    prompt.append(dict(type="text", text="按编号辨认各局部图中心的实物：" + "、".join(choices) + "。"))
    return _ask_valve(model, prompt, "valve_parts", schema(**{
        p["id"]: dict(type="string", enum=choices) for p in batch}))


def review_parts(model, image, detections, targets, data, call):
    views = _missing_part_views(detections, targets, data)
    if not views:
        return
    references, digests = _part_references(model)
    if digests:
        call["partReferences"] = digests
    capacity = 6 - len(digests)
    for start in range(0, len(views), capacity):
        batch = views[start:start+capacity]
        result, stats = _read_parts(model, image, batch, references)
        merge_call(call, stats)
        first = {p["id"]: data[p["id"]] for p in batch if p["id"] in data}
        call.setdefault("partReviews", []).append(dict(targets=batch, first=first, raw=result, **stats))
        for p in batch:
            # 复核只确认部件可见，不能由附件存在推断阀位、压力或整体齐全。
            if result[p["id"]] == p["name"]:
                if p["id"] not in first:
                    targets.append(p)
                data[p["id"]] = "可见"


def _locate_parts(model, image, part, window):
    """只找实物，不在找框的同时要求模型给出类别或阀位。"""
    prompt = _numbered_crops(image, [dict(part, window=window)])
    prompt.append(dict(type="text", text=(
        "逐一框出图中能分辨的仪表和报警附件。同类实物在不同位置分别列出。"
        "每个框用局部图千分制 [左,上,右,下]，没有则返回空列表。")))
    box = dict(type="array", items=dict(type="integer"), minItems=4, maxItems=4)
    return _ask_valve(model, prompt, "valve_local_objects", schema(boxes=dict(type="array", items=box)))


def _isolate_actuators(model, image, targets, data, call):
    """仅把混合批里未读出操作件的阀单独送回原专项；不动已核对的挂牌。"""
    valves = [p for p in targets if p["name"] in VALVES]
    windows = {c["id"]: c["window"] for c in call.get("crops", [])}
    batches = [batch for group in call.get("groups") or [call] for batch in group.get("batches", [])]
    mixed = {ref for batch in batches if len(batch["ids"]) > 1 for ref in batch["ids"]}
    for p in valves:
        ref = p["id"]
        if ref not in mixed or data[ref] != "可见" or ref not in windows:
            continue
        if unique_owner(p["bbox"], [item["bbox"] for item in valves]) is None:
            continue
        view = dict(p, name=ref + " " + p["name"], window=windows[ref])
        obj, stats = _read_batch(model, image, [p], [], [view], native=False)
        merge_call(call, stats)
        audit = dict(id=ref, first=data[ref], raw=dict(obj), **stats)
        call.setdefault("actuatorReviews", []).append(audit)
        if obj[ref] in {"开位指示", "关位指示"}:
            _verify_indicator(model, image, p, obj, call)
        if obj[ref] not in ("非目标", "不清", "可见"):
            data[ref] = obj[ref]
            audit["accepted"] = obj[ref]


def review_neighbours(model, image, detections, targets, data, call):
    _isolate_actuators(model, image, targets, data, call)
    extras = [p for review in call.get("partReviews", []) for p in review["targets"]
              if p.get("reviewOnly") and p["id"] not in data]
    if not extras:
        return
    original = _open_image(image)
    if original is None:
        raise ComponentError("无法读取阀组原图，请重新上传图片")
    groups = [r["bbox"] for r in candidate_regions(detections, limit=None) if r["name"] == PREFIX[:-1]]
    references, digests = _part_references(model)
    new = []
    for part in extras:
        window = valve_localization.neighbourhood(part["bbox"], original.size)
        raw, stats = _locate_parts(model, image, part, window)
        merge_call(call, stats)
        if not isinstance(raw["boxes"], list):
            raise InvalidResponse("附件定位格式错误，请重新检测")
        audit = dict(id=part["id"], window=window, raw=raw, proposals=[], **stats)
        call.setdefault("locationReviews", []).append(audit)
        owner = unique_owner(part["bbox"], groups)
        if owner is None:
            continue
        for local in raw["boxes"]:
            box = valve_localization.original_box(local, window, original.size)
            if not box or unique_owner(box, groups) != owner:
                continue
            if any(same_subject(box, p["bbox"]) and same_subject(p["bbox"], box)
                   for p in [*targets, *extras, *new]):
                continue
            key = f"{part['id']}N{len(audit['proposals']) + 1}"
            if key in data:
                raise ComponentError("附件定位编号重复，请重新检测")
            target = dict(id=key, bbox=box, name="局部附件", source="local_object", reviewOnly=True)
            if "group" in part:
                target["group"] = part["group"]
            audit["proposals"].append(dict(id=key, bbox=box))
            new.append(target)
    # 新位置按原图重新取景，不传定位结果的名称、置信度或回答。
    capacity = (6 - len(digests)) // 2
    for start in range(0, len(new), capacity):
        batch = new[start:start+capacity]
        result, stats = _read_parts(model, image, batch, references, size=original.size)
        merge_call(call, stats)
        crops = [dict(id=p["id"], window=crop_window(p, original.size, True),
                      detail=valve_localization.detail_window(p["bbox"], original.size)) for p in batch]
        call.setdefault("identifiedParts", []).append(dict(raw=result, crops=crops, **stats))
        for p in batch:
            reading = result[p["id"]]
            if reading in PARTS[1:]:
                targets.append(dict(p, name=reading))
                data[p["id"]] = "可见"


def _transcribe_plates(model, image, targets, data, call):
    """按同组实例复读候选挂牌；原图任务负责姿态，局部任务只抄字。"""
    candidates = {p["id"]: p for p in targets if p["name"] in VALVES and data[p["id"]] != "非目标"
                  and data.get(p["id"] + "_plate") in {"常开", "常闭"}}
    if not candidates:
        return
    windows = {c["id"]: c["window"] for c in call["crops"]}
    if not candidates.keys() <= windows.keys():
        raise ComponentError("阀门挂牌缺少对应局部图")
    refs = list(candidates)
    for start in range(0, len(refs), 6):
        ids = refs[start:start + 6]
        views = [dict(candidates[k], window=windows[k]) for k in ids]
        prompt = _numbered_crops(image, views)
        prompt.append(dict(type="text", text='按编号逐图抄录阀位挂牌上看清的原文。没有这块牌或看不清时填空字符串 ""。'
                           '不是读阀体铸字或铭牌，也不用判断阀门方向。'))
        result, stats = _ask_valve(model, prompt, "plate_transcription",
                            schema(**{ref: dict(type="string") for ref in ids}))
        merge_call(call, stats)
        call.setdefault("plateReviews", []).append(dict(
            ids=ids, first={k: data[k + "_plate"] for k in ids}, raw=result, **stats))
        for ref in ids:
            # 两次抄录不一致是文字歧义，不是阀位与挂牌不一致。
            key = ref + "_plate"
            second = result[ref].strip()
            if second != data[key]:
                data[key] = "挂牌读数冲突" if second in {"常开", "常闭"} else "不清"


def _read_group(model, image, targets, plan):
    data, call = read_positions(model, image, targets, plan)
    native = model_reports()
    if native:
        # 与核牌后的 fieldFacts 分开保留，避免重读覆盖第一次的审计记录。
        call["reading"] = dict(data)
        windows = {crop["id"]: crop["window"] for crop in call["crops"]}
    if valve_evidence():
        for p in targets:
            if p["name"] in VALVES and data[p["id"]] in {"开位指示", "关位指示"}:
                _verify_indicator(model, image, p, data, call)
        _transcribe_plates(model, image, targets, data, call)
        return data, call
    # 只有指示牌与开位线索冲突时才复读文字。不提供上次答案，也不用挂牌推断实际开度。
    for target in targets:
        ref = target["id"]
        if data[ref] not in OPEN_CUES or data.get(ref + "_plate") != "常闭":
            continue
        view = dict(target, window=windows[ref]) if native else target
        local = image_review_content(image, "只读这一阀门旁挂牌上的文字，忽略邻近阀门。", views=[view],
                                     close_up=True)
        local.append(dict(type="text", text="只抄录能逐字看清且属于该阀的牌面。区分开与闭，"
                          "看不清或牌不属于该阀选不清。不要由手柄方向猜字。"))
        check, second = _ask_valve(model, local, "plate_check",
                            schema(plate=dict(type="string", enum=["不清", "常开", "常闭"])))
        call.setdefault("plateReviews", []).append(dict(id=ref, first="常闭", second=check["plate"],
                                                       seconds=second["seconds"]))
        merge_call(call, second)
        if check["plate"] != data[ref + "_plate"]:
            data[ref + "_plate"] = "不清"
    return data, call


def _component_scene(components, groups):
    """同组同名只写一次。只有每组都有观察证据时，才能合并为各组共有。"""
    by_owners = {}
    for name in PARTS + TARGETS:
        owners = components.get(name)
        if owners:
            by_owners.setdefault(tuple(sorted(owners)), []).append(name)
    lines = []
    for owners, names in by_owners.items():
        if len(groups) == 1:
            subject = "图中"
        elif len(owners) == len(groups):
            subject = "各组均"
        else:
            subject = "第" + "、".join(map(str, owners)) + "组"
        lines.append(subject + "可见" + "、".join(names))
    return "；".join(lines)


def observations(targets, data, plan, *, native=False):
    """现场所见与风险共用读数。进出口都得到直接开位证据才排除整项。"""
    visible, details, basis, risks, facts, checks = [], [], [], [], [], []
    states = {}
    linked = valve_evidence()
    positions = {}
    poses = {}
    components = {}
    plate_notes = []
    groups = {p.get("group") for p in targets}
    for p in targets:
        ref, name = p["id"], p["name"]
        group = p.get("group")
        prefix = f"第{group}组" if group else ""
        value = data[ref]
        plate = data.get(ref + "_plate")
        if linked and plate == "挂牌读数冲突":
            plate_notes.append(f"{prefix}{name}挂牌文字两次读数不一致，需核对原牌")
            plate = "不清"
        detail = data.get(ref + "_basis", "").strip().rstrip("。；")
        if detail:
            basis.append(f"{prefix}{name}：{detail}")
        if value == "不清" and plate in {"常开", "常闭"} and (not (native or linked) or name != "报警管路"):
            details.append((ref, f"{prefix}{name}局部读到“{plate}”，未读清阀位"))
            basis.append("挂牌是要求，不能代替实际开度")
        if value in {"不清", "非目标"}:
            continue
        visible.append(name)
        if linked and (name not in VALVES or (value == "可见" and plate not in {"常开", "常闭"})):
            components.setdefault(name, set()).add(group)
        # 管线候选没有绑定到单只阀轴。保留画面方向，不能拿三通或相邻立管推断阀位。
        if name == "报警管路":
            text = "报警管路可见"
            if value in AXES:
                text = f"报警管路局部可见{value[1]}向管段和{value[3]}向构件"
                if linked:
                    text += "，未能辨清构件与阀轴的连接"
                details.append((ref, prefix + text))
                basis.append("该构件与支管阀轴的连接未确认，不能据此推断开闭")
            facts.append(dict(id=ref, bbox=p["bbox"], text=prefix + text, kind="visual"))
            continue
        relative = value in {"管柄同向", "管柄横跨", "柄端朝镜头疑闭"}
        text = name + ("：" if value in AXES or relative else "") + STATUS[value]
        if linked and name in VALVES and (value in DIRECTIONS or relative or value in {"开启迹象", "疑似关闭"}):
            if value in AXES or relative:
                source = "lever"
            else:
                source = "indicator" if value in {"开位指示", "关位指示"} else "unverified_indicator"
            positions[ref] = dict(role=name, source=source,
                                  direction="open" if value in OPEN_CUES else "closed")
        text = prefix + text
        if plate in {"常开", "常闭"}:
            text += f"，挂牌“{plate}”"
            basis.append("挂牌是要求，不能代替实际开度")
        if value == "模块亮灯":
            if linked:
                text += "，系统可能处于测试工况"
            basis.append("亮灯可能与现场测试有关，不能单凭灯光确定工况")
        if (value in AXES or relative) and not detail:
            handle = "手柄" if relative else "长柄"
            basis.append(handle + "与同一管段的画面夹角只提供开闭线索")
        if value == "手轮":
            basis.append("手轮朝向不能说明开度")
        if value in {"开位指示", "关位指示"}:
            basis.append("开度以该阀的阀位指示为据")
        if linked and name in VALVES and relative:
            # 只合并同一组且姿态、挂牌一致的文字，底层读数和风险仍按实例保存。
            poses.setdefault((prefix, value, plate), []).append((ref, name))
        elif value != "可见" or plate in {"常开", "常闭"}:
            details.append((ref, text))
        facts.append(dict(id=ref, bbox=p["bbox"], text=text, kind="visual"))
        label = MAIN if name in ROLES[:2] else BRANCH if name == ROLES[2] else None
        if linked and value == "读数冲突":
            clue = finding("阀位读数冲突", text, p["bbox"], "field", ref)
            clue["action"] = f"请现场核对{prefix}{name}的开度窗或刻度指针。"
            risks.append(clue)
            continue
        open_against_plate = plate == "常闭" and value in OPEN_CUES
        if (native or linked) and open_against_plate:
            # 方向和挂牌不一致是独立线索，不是「该阀关闭」的证据。
            conflict = text + "，阀位与挂牌不一致" if linked else f"{prefix}{name}有开启迹象，与“常闭”挂牌不一致"
            clue = finding("阀位与挂牌不一致", conflict, p["bbox"], "field", ref)
            subject = prefix + name if linked and group else "该阀"
            clue["action"] = f"请现场核对{subject}的开度指示、挂牌归属和规定阀位。"
            risks.append(clue)
            if name in ROLES and value == "开位指示":
                states[group, name] = ("refuted", ref)
            continue
        # 管线框不是控制阀，只有对应控制阀的直接读数才可升级为明确证据。
        if name in ROLES and value in {"开位指示", "关位指示"}:
            states[group, name] = ("supported" if value == "关位指示" else "refuted", ref)
        elif (value in {"管横柄竖", "管竖柄横", "管柄横跨", "柄端朝镜头疑闭", "关位指示", "疑似关闭"}
              and (plate != "常闭" or (linked and name in ROLES))
              or open_against_plate):
            clue = finding(label or "管网阀位置异常", text, p["bbox"], "field", ref)
            if linked and (relative or value in AXES):
                clue["action"] = f"请现场核对{prefix}{name}的实际开度，补拍阀柄与两端接管。"
            elif linked and group:
                clue["action"] = f"请现场核对{prefix}{name}的实际开度。"
            risks.append(clue)
    for item in plan:
        label = item["label"]
        roles = ROLES[:2] if label == MAIN else ROLES[2:]
        readings = [v for (_, role), v in states.items() if role in roles]
        supporting = [ref for state, ref in readings if state == "supported"]
        all_read = len(readings) == len(groups) * len(roles)
        state = "supported" if supporting else "refuted" if all_read else "uncertain"
        check = dict(label=label, state=state, evidence_ids=supporting or [ref for _, ref in readings])
        if linked:
            # 局部方向供报告引用，不能拿它排除整组隐患，或为另一只阀的关闭作证。
            check["positionIds"] = [ref for ref, pos in positions.items() if pos["role"] in roles]
        checks.append(check)
    if linked:
        # 报告陈述可见种类，不把候选框的数量当作已清点的实物数量。
        scene = _component_scene(components, groups)
    else:
        scene = "、".join(n if c == 1 else f"{c}个{n}" for n, c in Counter(visible).items())
    sentences = []
    if linked and visible:
        sentences.append("图片为湿式报警阀组" + ("，" + scene if scene else ""))
    elif scene:
        sentences.append("图中可见" + scene)
    risk_ids = {ref for item in risks for ref in item["evidenceIds"]} if linked else set()
    if linked:
        # 关位读数与方向线索各自逐阀展示，不在全景中再抄一次。
        risk_ids.update(ref for c in checks if c["state"] == "supported" for ref in c["evidence_ids"])
    for (prefix, value, plate), members in poses.items():
        # 告警项已有自己的逐阀说明，避免与正文中其他组的观察重复。
        names = [name for ref, name in members if ref not in risk_ids]
        if not names:
            continue
        # 同一组同一种读数按管路角色叙述，不能让置信度排序决定报告顺序。
        statement = prefix + "、".join(sorted(names, key=VALVES.index)) + "的" + STATUS[value]
        if plate in {"常开", "常闭"}:
            statement += f"，挂牌为“{plate}”"
        sentences.append(statement)
    sentences.extend(text for ref, text in details if ref not in risk_ids)
    sentences.extend(plate_notes)
    body = "".join(v + "。" for v in sentences)
    if not basis and scene:
        basis.append("部件可见，但没有足够的阀位指示或手柄方向证据")
    complete = CORE in visible and all(c["state"] != "uncertain" for c in checks)
    if len(groups) > 1:
        body = "阀组按画面从左到右编号。" + body
    if any(p.get("partialGroup") for p in targets):
        note = "以下仅核对能对应到同一阀体的一组。" if native or linked else "以下仅核对画面中完整的一组，边缘阀组未拍全。"
        if len(groups) == 1:
            body = note + body
        complete = False
    return dict(checks=checks, observations=facts, spatialRisks=risks, fieldFacts=data, fieldTargets=targets,
                **({"valvePositions": positions} if linked else {}),
                fieldScene=body, fieldBasis="；".join(dict.fromkeys(basis)) + ("。" if basis else ""),
                captureContext="onsite", scopeComplete=complete)
