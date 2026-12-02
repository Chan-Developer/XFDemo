"""Fixed-square CPU inference; choose one confidence threshold on val, freeze for test."""
import argparse
import ast
import json
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
import torch
import yaml
from ultralytics import YOLO

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--dataset", type=Path, required=True)
parser.add_argument("--onnx", type=Path, required=True)
parser.add_argument("--weights", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
root = args.dataset
opts = ort.SessionOptions()
opts.intra_op_num_threads = 4
cv2.setNumThreads(1)
session = ort.InferenceSession(str(args.onnx), opts, providers=['CPUExecutionProvider'])
names = ast.literal_eval(session.get_modelmeta().custom_metadata_map['names'])
assert names == yaml.safe_load((root/'data.yaml').read_text())['names'] and len(names) == 64
torch.set_num_threads(4)
model = YOLO(str(args.weights)).model.float().eval().fuse()
grid = np.array([.1,.15,.2,.25,.3,.35,.4,.45,.5,.55,.6])
report = {'names': list(names.values()), 'splits': {}}
for split in ['val','test']:
    files = sorted((root/'images'/split).iterdir())
    counts = np.zeros((len(grid),3),dtype=int)
    for i,path in enumerate(files):
        img = cv2.imread(str(path))
        h,w = img.shape[:2]
        scale = 1280/max(h,w)
        nw,nh = round(w*scale),round(h*scale)
        dx,dy = (1280-nw)//2,(1280-nh)//2
        canvas = np.full((1280,1280,3),114,np.uint8)
        canvas[dy:dy+nh,dx:dx+nw] = cv2.resize(img,(nw,nh))
        x = np.ascontiguousarray(canvas[:,:,::-1].transpose(2,0,1)[None],dtype=np.float32)/255
        out = session.run(None,{session.get_inputs()[0].name:x})[0]
        assert out.shape == (1,68,33600)
        if i < 2:
            with torch.inference_mode():
                ref = model(torch.from_numpy(x))[0].numpy()
            assert np.allclose(ref[:,:4],out[:,:4],atol=.08,rtol=.001)
            assert np.max(np.abs(ref[:,4:]-out[:,4:])) < .001
        b = out[0].T
        cls = b[:,4:].argmax(1)
        scores = b[np.arange(len(b)),cls+4]
        boxes = b[:,:4].copy()
        boxes[:,:2] -= boxes[:,2:]/2
        truth = np.array([list(map(float,line.split())) for line in (root/'labels'/split/(path.stem+'.txt')).read_text().splitlines() if line.strip()]).reshape(-1,5)
        gt = truth[:,1:]*[nw,nh,nw,nh]
        gt[:,:2] += [dx,dy]-gt[:,2:]/2
        totalgt=len(gt)
        hits,scores_kept=[],[]
        for c in np.unique(cls[scores>=grid.min()]):
            ids=np.flatnonzero((cls==c)&(scores>=grid.min()))
            keep=cv2.dnn.NMSBoxes(boxes[ids].tolist(),scores[ids].tolist(),.09999,.45)
            targets=gt[truth[:,0]==c]
            used=np.zeros(len(targets),bool)
            for idx in ids[np.asarray(keep).reshape(-1).astype(int)]:
                p=boxes[idx]
                inter=np.maximum(0,np.minimum(p[:2]+p[2:],targets[:,:2]+targets[:,2:])-np.maximum(p[:2],targets[:,:2])).prod(1)
                iou=inter/np.maximum(1e-10,p[2:].prod()+targets[:,2:].prod(1)-inter)
                iou[used]=0
                hit=bool(iou.size and iou.max()>=.5)
                if hit: used[iou.argmax()]=True
                hits.append(hit)
                scores_kept.append(scores[idx])
        for j,t in enumerate(grid):
            selected=np.asarray(scores_kept)>=t
            counts[j]+=[np.asarray(hits,dtype=int)[selected].sum(),selected.sum(),totalgt]
        if i%100==0: print(split,i,flush=True)
    rows=[]
    for t,(tp,p,g) in zip(grid,counts.tolist()):
        rows.append(dict(threshold=t,tp=tp,pred=p,gt=g,precision=tp/max(p,1),recall=tp/max(g,1),f1=2*tp/max(p+g,1)))
    if split=='val': report['balanced']=max(rows,key=lambda r:r['f1'])['threshold']
    report['splits'][split]={'images':len(files),'scores':rows}
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(split,report['balanced'],flush=True)
