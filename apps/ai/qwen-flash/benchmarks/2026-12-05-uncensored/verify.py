import sys; sys.argv=["x","none"]
exec(open("/tmp/uncensor_nvfp4.py").read().split("if sys.argv[1] == \"validate\":")[0])
import json
dst_ix=json.load(open(f"{DST}/model.safetensors.index.json"))["weight_map"]
def get(d,ix,n):
    with safe_open(f"{d}/{ix[n]}","pt") as f: return f.get_tensor(n)
def unpack(p): return torch.stack([p & 0xF, p >> 4], -1).reshape(p.shape[0], -1)
def deq4(d,ix,n):
    c=unpack(get(d,ix,n+".weight")); bs=get(d,ix,n+".weight_scale"); s2=float(get(d,ix,n+".weight_scale_2"))
    v=FP4_GRID[(c&7).long()]*torch.where(c>=8,-1.0,1.0)
    return (v.reshape(c.shape[0],-1,16)*(bs.float()*s2).unsqueeze(-1)).reshape(c.shape[0],-1)
def deq8(d,ix,n):
    q=get(d,ix,n+".weight").float(); sc=get(d,ix,n+".weight_scale")
    return (q.reshape(q.shape[0],-1,32)*torch.exp2(sc.float()-127).unsqueeze(-1)).reshape(q.shape)
for L in (8,20,33):
    t=f"{P}{L}.mlp.experts.down_proj"; B=edit[t+".B"].float()
    r=[]
    for e in (0,77,255):
        n=t.replace(".down_proj",f".{e}.down_proj")
        a=(B.T@deq4(SRC,src_ix,n)).norm(); b=(B.T@deq4(DST,dst_ix,n)).norm(); r.append(round((b/a).item(),3))
    print(f"L{L} experts refusal-component ratio new/old:", r, "(target ~0.5)")
for t in [f"{P}8.linear_attn.out_proj.weight", f"{P}11.self_attn.o_proj.weight"]:
    B=edit[t+".B"].float(); n=t[:-7]
    print(t.split("layers.")[1], "ratio", round(((B.T@deq8(DST,dst_ix,n)).norm()/(B.T@deq8(SRC,src_ix,n)).norm()).item(),3))
t=f"{P}8.mlp.shared_expert.down_proj.weight"; B=edit[t+".B"].float()
print("shared ratio", round(((B.T@get(DST,dst_ix,t).float()).norm()/(B.T@get(SRC,src_ix,t).float()).norm()).item(),3))
n=f"{P}5.mlp.experts.3.down_proj.weight"; print("unedited L5 identical:", torch.equal(get(SRC,src_ix,n),get(DST,dst_ix,n)))
n=f"{P}36.mlp.experts.3.down_proj.weight"; print("unedited L36 identical:", torch.equal(get(SRC,src_ix,n),get(DST,dst_ix,n)))
