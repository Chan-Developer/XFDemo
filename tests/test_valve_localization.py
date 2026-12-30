import json
import hashlib
import subprocess
from unittest.mock import Mock
from types import SimpleNamespace

import pytest
from backend.infrastructure.vision import yolo_detector
from backend.modules.inspection import field_route as route, valve_localization as loc
from backend.modules.inspection.evidence_gate import _conclude
from backend.modules.inspection.evidence_summary import render_evidence
from PIL import Image
import base64,io

plan=[dict(label=route.MAIN),dict(label=route.BRANCH)]
@pytest.fixture(autouse=True)
def candidate_only(monkeypatch):
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE", "1")
    monkeypatch.setenv("XF_V156_MODEL_REPORT", "0")

def source():
    buf=io.BytesIO()
    Image.new("RGB",(300,300)).save(buf,format="JPEG")
    return "data:image/jpeg;base64,"+base64.b64encode(buf.getvalue()).decode()
def branches(items, result):
    return loc.review_candidates(items, result, route.VALVES)


def setup():
    body=dict(id="T1",name=route.CORE,bbox=[.41,.4,.6,.6])
    inlet=dict(id="T2",name=route.ROLES[0],bbox=[.4,.7,.61,.9])
    pipe=dict(id="T3",name="报警管路",bbox=[.61,.5,.92,.6])
    return [body,inlet,pipe]
def candidate(box=(.68,.43,.8,.57)):
    return dict(className=route.PREFIX+route.ROLES[2],bboxNorm=box,confidence=.20,reviewOnly=True)
def api(*values):
    return SimpleNamespace(invoke=Mock(side_effect=[SimpleNamespace(content=json.dumps(v),usage={"total_tokens":2}) for v in values]))
primary=dict(T1="可见",T2="管柄同向",T2_plate="不清",T3="可见")

@pytest.mark.parametrize("value",["管柄同向","管柄横跨","手轮","齿轮箱","非目标","不清"])
def test_instance(monkeypatch,value):
    lookup=Mock(return_value=dict(imgsz=1536,reviewCandidates=[candidate()]))
    monkeypatch.setattr(yolo_detector,"run_yolo_detection",lookup)
    targets=setup()
    model=api(primary,dict(T3V=value,T3V_plate="不清"))
    data,call=route.read(model,source(),targets,plan)
    assert model.invoke.call_count==2 and call["usage"]["total_tokens"]==4
    assert call["branchReview"]["readings"][0]["raw"]["T3V"]==value
    assert all(data[k]==v for k,v in primary.items())
    assert (len(targets)==4)==(value not in ["非目标","不清"])
    result=route.observations(targets,data,plan)
    result.update(checkPlan=dict(branch=route.KEY,items=plan))
    _conclude(result,result["scopeComplete"])
    _,body=render_evidence(result,"湿式报警阀组")
    assert not result["labels"] and "进水口控制阀" in body
    assert result["checks"][0]["positionIds"]==["T2"]
    assert result["checks"][1]["positionIds"]==(["T3V"] if value.startswith("管柄") else [])
    if value=="管柄横跨":
        f,=result["screening"]["findings"]
        assert f["evidenceIds"]==["T3V"] and f["bbox"]==list(candidate()["bboxNorm"])
    elif value in ("非目标","不清"):
        assert "T3V" not in data and len(call["crops"])==3 and "报警管路控制阀" not in body.split("三、")[0]
    else:
        assert not result["spatialRisks"]
@pytest.mark.parametrize("bad",[[],[candidate((.13,.4,.24,.49))],[candidate(),candidate()],[candidate((0,0,0,.2))]])
def test_nothing_or_dispute(bad):
    assert not branches(setup(),dict(reviewCandidates=bad))

def test_instance_binding():
    a,b,p=setup()
    targets=[dict(x,group=1) for x in [a,b,p]]
    other=dict(p,group=2,id="G2T3")
    extra=dict(reviewCandidates=[candidate()])
    assert not branches(targets+[other],extra)
    other["bbox"]=[.01,.4,.29,.5]
    linked,=branches(targets+[other],extra)
    assert linked["group"]==1 and linked["parent"]=="T3"
    assert not branches(targets+[linked],extra)
    assert not branches(targets+[dict(linked,name=route.ROLES[1])],extra)

def test_failure_not_a_result(monkeypatch):
    monkeypatch.setattr(yolo_detector,"run_yolo_detection",Mock(return_value={"reason":"timeout"}))
    with pytest.raises(route.ComponentError):
        route.read(api(primary),source(),setup(),plan)


def test_main_and_branch_share_coordinates_but_not_images(monkeypatch):
    targets=setup()[:2]+[dict(id="V",name=route.ROLES[2],bbox=[.61,.5,.82,.6])]
    hint=dict(id="V",bbox=targets[-1]["bbox"],shape="cross",size=[300,300],
              source=[[205,158],[205,178],[195,158],[233,158]])
    monkeypatch.setattr(loc, "projections",lambda *args:{"V":hint})
    model=api(dict(T1="可见",T2="手轮",T2_plate="不清"),dict(V="管柄同向",V_plate="不清"))
    data,call=route.read(model,source(),targets,plan)
    assert len(call["batches"])==2
    main,branch=call["batches"]
    assert main["ids"]==["T2","T1"] and branch["ids"]==["V"]
    a,b=[c.args[0][0]["content"] for c in model.invoke.call_args_list]
    assert "主管定位" in a[-1]["text"] and "局部外观候选" not in a[-1]["text"]
    assert "主管定位" not in b[-1]["text"] and "候选转轴" in b[-1]["text"]
    assert [sum(x["type"]=="image_url" for x in c) for c in (a,b)]==[3,2]
    assert [v["id"] for v in call["crops"]]==["T2","T1","V"]
    assert not any("projection" in item for item in targets)
    assert data['V']=="管柄同向" and data["T2"]=="手轮"
    assert branch["geometry"]["shape"]=="cross"
    assert not route.observations(targets,data,plan)["spatialRisks"]


def test_tight_view_contains_edge_pixels_without_crossing_frame():
    assert loc.detail_window([0,.201,.603,1],(301,261))==[0,52,182,261]


def test_no_extra_view_for_points_on_another_valve(monkeypatch):
    t = dict(id="V", name=route.ROLES[2], bbox=[.6,.5,.8,.6])
    hint = dict(t, size=[300,300], shape="cross", source=[[0,0],[220,155],[190,142],[260,155]])
    monkeypatch.setattr(loc,"projections",lambda *args:{"V":hint})
    model=api(dict(V="手轮", V_plate="不清"))
    _, trace=route.read(model,source(),[t],plan)
    assert "detail" not in trace["batches"][0]
    assert trace["batches"][0]["geometry"]["sent"]==""


def test_baseline_does_not_add_close_up(monkeypatch):
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE", "0")
    v = dict(id="V",name=route.ROLES[2],bbox=[.61,.5,.82,.6])
    model=api(dict(V="手轮",V_plate="不清"))
    _, trace=route.read_positions(model,source(),[v],plan)
    message=model.invoke.call_args.args[0][0]["content"]
    assert sum(i["type"]=="image_url" for i in message)==2
    assert "detail" not in trace


def test_position_never_transferred_or_projected_off_crop():
    valve=dict(id="B", bbox=[0,0,.2,.2])
    hint=dict(valve,size=[300,300],source=[[2,10],[20,5],[22,4],[120,9]],shape="cross")
    assert loc.local_projection(hint,valve,[0,0,100,100],(300,300))==""
    for wrong in [dict(hint,id="other"),dict(hint,bbox=[.2,.2,.3,.4]),dict(hint,size=[3,30])]:
        with pytest.raises(route.ComponentError):
            loc.local_projection(wrong,valve,[0,0,200,200],(300,300))


def test_two_groups_keep_own_refs_in_one_cpu_job(monkeypatch,tmp_path):
    monkeypatch.setattr(loc,"ARTIFACT_ROOT",tmp_path)
    monkeypatch.setenv("XF_POSE_PYTHON", "/opt/pose/bin/python")
    pic=source()
    items=[dict(id="G1V",name=route.ROLES[2],bbox=[0,0,.2,.2]),
           dict(id="G2V",name=route.ROLES[2],bbox=[.4,.4,.6,.6])]
    assert loc.projections(pic,items)=={}
    (tmp_path/"valve_pose").mkdir()
    reply=dict(sha=hashlib.sha256(base64.b64decode(pic.split(",")[1])).hexdigest(),size=[300,300],
               records={p['id']:dict(bbox=p["bbox"],source=[[2,10],[20,5],[22,4],[24,4]],shape="short") for p in items})
    mock=Mock(return_value=SimpleNamespace(stdout=json.dumps(reply)))
    monkeypatch.setattr(loc.subprocess,"run",mock)
    records=loc.projections(pic,items)
    assert mock.call_count==1 and mock.call_args.kwargs['env']['CUDA_VISIBLE_DEVICES']==""
    assert mock.call_args.args[0][0]=="/opt/pose/bin/python"
    assert mock.call_args.args[0][3]=="valve_keypoints.measure"
    assert (mock.call_args.kwargs["cwd"]/"valve_keypoints"/"measure.py").is_file()
    assert [r["id"] for r in records.values()]==["G1V","G2V"]
    for invalid in [dict(reply,sha="wrong"),dict(reply,records={}),dict(reply,records={
        **reply['records'],"G2V":reply["records"]["G1V"]})]:
        mock.return_value.stdout=json.dumps(invalid)
        with pytest.raises(route.ComponentError):
            loc.projections(pic,items)
    mock.side_effect=subprocess.TimeoutExpired("measure",1)
    with pytest.raises(route.ComponentError):
        loc.projections(pic,items)


def test_never_overwrite_existing_branch_or_recheck_v155(monkeypatch):
    lookup=Mock(side_effect=AssertionError)
    monkeypatch.setattr(yolo_detector,"run_yolo_detection",lookup)
    old=setup()+[dict(id="T4",name=route.ROLES[2],bbox=[.7,.4,.8,.6])]
    assert loc.supplement(source(),old,route.VALVES)==([],None)
    with pytest.raises(route.ComponentError,match="重复"):
        route.read(api(),source(),[old[0],old[0]],plan)
    monkeypatch.setenv("XF_V156_VALVE_EVIDENCE","0")
    model=api(dict(T1="可见",T2="手轮",T2_plate="不清",T3="可见",T3_plate="不清"))
    data,call=route.read(model,source(),setup(),plan)
    assert "branchReview" not in call and data["T2"]=="手轮" and model.invoke.call_count==1
