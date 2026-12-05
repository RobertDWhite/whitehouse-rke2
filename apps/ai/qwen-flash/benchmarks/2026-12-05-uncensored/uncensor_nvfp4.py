"""Apply OpenUncensored's directional-ablation edit (edit.safetensors) to the
local-inference-lab Qwen4-35B-A3B NVFP4 checkpoint.

Edited tensors are rebuilt from Qwen's original BF16 weights (read by HTTP range
through a LAN relay), edited in float32 (W' = W - s * B B^T W on the output dim),
then quantized into the checkpoint's own formats:
  shared_expert.down_proj  BF16
  linear_attn.out_proj / self_attn.o_proj  MXFP8 (E4M3, E8M0 scale per 32)
  mlp.experts.N.down_proj  NVFP4 (E2M1, E4M3 scale per 16, fp32 global scale)

  validate: quantize UNEDITED base weights and compare with the shipped tensors
  apply:    write a new checkpoint dir (changed shards rewritten, the rest hard-linked)
"""
import json, os, struct, sys, urllib.request
import torch
from safetensors import safe_open
from safetensors.torch import save_file

SRC = "/hf/qwen4/Qwen4-35B-A3B-NVFP4-2dcbb0b"
DST = "/hf/qwen4/Qwen4-35B-A3B-NVFP4-uncensored-2dcbb0b"
BASE = "http://10.100.0.70:8766"
EDIT = "/hf/qwen4/edit.safetensors"
P = "model.language_model.layers."

# ---------------------------------------------------------------- base reader
_hdr = {}
def _get(path, a, b):
    r = urllib.request.Request(f"{BASE}/{path}", headers={"Range": f"bytes={a}-{b}"})
    import time
    for i in range(30):
        try:
            with urllib.request.urlopen(r, timeout=300) as f:
                data = f.read()
            if len(data) == b - a + 1:
                return data
        except Exception as e:
            print("  retry", path, a, e, flush=True)
            time.sleep(min(60, 2 ** i))
    raise RuntimeError(f"range read failed {path} {a}-{b}")

base_ix = json.loads(urllib.request.urlopen(f"{BASE}/model.safetensors.index.json").read())["weight_map"]

def base_tensor(name):
    shard = base_ix[name]
    if shard not in _hdr:
        n = struct.unpack("<Q", _get(shard, 0, 7))[0]
        _hdr[shard] = (8 + n, json.loads(_get(shard, 8, 8 + n - 1)))
    off, h = _hdr[shard]
    m = h[name]
    assert m["dtype"] == "BF16", m
    a, b = m["data_offsets"]
    raw = bytearray(_get(shard, off + a, off + b - 1))
    return torch.frombuffer(raw, dtype=torch.bfloat16).reshape(m["shape"]).clone()

# ---------------------------------------------------------------- quantizers
E4M3_MAX = 448.0
FP4_GRID = torch.tensor([0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0])

def quant_mxfp8(w):
    """[out, in] float -> (F8_E4M3 [out, in], U8 E8M0 [out, in/32])"""
    o, i = w.shape
    g = w.float().reshape(o, i // 32, 32)
    amax = g.abs().amax(-1).clamp(min=2.0 ** -127)
    e = torch.floor(torch.log2(amax)) - 8          # E4M3 emax = 8
    e = e.clamp(-127, 127)
    q = (g / torch.exp2(e).unsqueeze(-1)).clamp(-E4M3_MAX, E4M3_MAX).to(torch.float8_e4m3fn)
    return q.reshape(o, i), (e + 127).to(torch.uint8)

def quant_mxfp8_ceil(w):
    o, i = w.shape
    g = w.float().reshape(o, i // 32, 32)
    amax = g.abs().amax(-1).clamp(min=2.0 ** -127)
    e = torch.ceil(torch.log2(amax / E4M3_MAX)).clamp(-127, 127)
    q = (g / torch.exp2(e).unsqueeze(-1)).clamp(-E4M3_MAX, E4M3_MAX).to(torch.float8_e4m3fn)
    return q.reshape(o, i), (e + 127).to(torch.uint8)

def fp4_codes(x):
    """float -> E2M1 code (sign in bit 3), round to nearest, ties to even code."""
    s = (x < 0).to(torch.uint8) << 3
    a = x.abs().clamp(max=6.0)
    d = (a.unsqueeze(-1) - FP4_GRID).abs()
    idx = d.argmin(-1)
    # ties: argmin picks the lower index; prefer even mantissa (even code)
    best = d.gather(-1, idx.unsqueeze(-1)).squeeze(-1)
    nxt = (idx + 1).clamp(max=7)
    tie = (d.gather(-1, nxt.unsqueeze(-1)).squeeze(-1) == best) & (nxt != idx) & (idx % 2 == 1)
    idx = torch.where(tie, nxt, idx)
    s = torch.where(idx == 0, torch.zeros_like(s), s)
    return idx.to(torch.uint8) | s

def quant_nvfp4(w, s2=None):
    """[out, in] float -> (U8 packed [out, in/2], F8_E4M3 [out, in/16], f32 scalar)"""
    w = w.float()
    o, i = w.shape
    if s2 is None:
        s2 = w.abs().amax() / (6.0 * E4M3_MAX)
    g = w.reshape(o, i // 16, 16)
    bs = (g.abs().amax(-1) / 6.0 / s2).clamp(max=E4M3_MAX).to(torch.float8_e4m3fn)
    scale = bs.float() * s2
    scale = torch.where(scale == 0, torch.ones_like(scale), scale)
    c = fp4_codes(g / scale.unsqueeze(-1)).reshape(o, i)
    packed = c[:, 0::2] | (c[:, 1::2] << 4)
    return packed, bs, torch.tensor(float(s2), dtype=torch.float32)

# ---------------------------------------------------------------- edit
edit = {}
with safe_open(EDIT, "pt") as f:
    for k in f.keys():
        edit[k] = f.get_tensor(k)
targets = sorted({k[:-2] for k in edit if k.endswith(".B")})
assert len(targets) == 78, len(targets)

def apply_edit(name, w):
    B = edit[name + ".B"].float()
    s = float(edit[name + ".s"])
    w = w.float()
    if w.dim() == 3:   # fused experts [E, out, in]
        return w - s * torch.einsum("hk,gk,egi->ehi", B, B, w)
    return w - s * B @ (B.T @ w)

src_ix = json.load(open(f"{SRC}/model.safetensors.index.json"))["weight_map"]

def shipped(name):
    with safe_open(f"{SRC}/{src_ix[name]}", "pt") as f:
        return f.get_tensor(name)

def new_tensors_for(target, do_edit=True):
    """Return {checkpoint_name: tensor} replacing what the NVFP4 checkpoint holds."""
    w = base_tensor(target if target in base_ix else target)
    if do_edit:
        w = apply_edit(target, w)
    out = {}
    if ".mlp.experts.down_proj" in target:
        pre = target.replace(".down_proj", "")
        for e in range(w.shape[0]):
            n = f"{pre}.{e}.down_proj"
            q, bs, s2 = quant_nvfp4(w[e])
            out[n + ".weight"], out[n + ".weight_scale"], out[n + ".weight_scale_2"] = q, bs, s2
    elif "shared_expert.down_proj" in target:
        out[target] = w.to(torch.bfloat16)
    else:  # out_proj / o_proj, MXFP8
        q, sc = quant_mxfp8_ceil(w)
        n = target[: -len(".weight")]
        out[n + ".weight"], out[n + ".weight_scale"] = q, sc
    return out

def cmp(a, b):
    if a.dtype in (torch.float8_e4m3fn,):
        a, b = a.view(torch.uint8), b.view(torch.uint8)
    if a.dim() == 0:
        return float(a), float(b)
    return f"{(a == b).float().mean().item():.5f} equal"

if sys.argv[1] == "validate":
    for t in [f"{P}8.linear_attn.out_proj.weight", f"{P}11.self_attn.o_proj.weight",
              f"{P}8.mlp.shared_expert.down_proj.weight", f"{P}8.mlp.experts.down_proj"]:
        print("==", t, flush=True)
        new = new_tensors_for(t, do_edit=False)
        keys = list(new)[:8] if "experts.down_proj" in t else list(new)
        for k in keys:
            print("  ", k.split("layers.")[1], cmp(new[k], shipped(k)), flush=True)
        if "out_proj" in t:
            w = base_tensor(t); q, sc = quant_mxfp8_ceil(w)
            print("   ceil-variant", cmp(q, shipped(t)), cmp(sc, shipped(t[:-7] + ".weight_scale")))
        if "experts.down_proj" in t:  # also check with the shipped global scale
            w = base_tensor(t)
            for e in range(3):
                n = t.replace(".down_proj", f".{e}.down_proj")
                s2 = shipped(n + ".weight_scale_2")
                q, bs, _ = quant_nvfp4(w[e], s2=s2.float())
                print(f"   e{e} with shipped s2: weight {cmp(q, shipped(n + '.weight'))}, scale {cmp(bs, shipped(n + '.weight_scale'))}")
    sys.exit()

if sys.argv[1] == "apply":
    os.makedirs(DST, exist_ok=True)
    repl = {}
    for i, t in enumerate(targets):
        repl.update(new_tensors_for(t))
        print(f"{i + 1}/78 {t.split('layers.')[1]}", flush=True)
    by_shard = {}
    for k in repl:
        by_shard.setdefault(src_ix[k], []).append(k)
    for fn in sorted(os.listdir(SRC)):
        if fn.startswith(".") or fn in by_shard:
            continue
        s, d = f"{SRC}/{fn}", f"{DST}/{fn}"
        if os.path.isdir(s):
            os.makedirs(d, exist_ok=True)
            for x in os.listdir(s):
                if not os.path.exists(f"{d}/{x}"): os.link(f"{s}/{x}", f"{d}/{x}")
        elif not os.path.exists(d):
            os.link(s, d)
    for shard, ks in sorted(by_shard.items()):
        tensors = {}
        with safe_open(f"{SRC}/{shard}", "pt") as f:
            meta = f.metadata()
            for k in f.keys():
                tensors[k] = f.get_tensor(k)
        for k in ks:
            assert tensors[k].shape == repl[k].shape and tensors[k].dtype == repl[k].dtype, (k, tensors[k].shape, repl[k].shape, tensors[k].dtype, repl[k].dtype)
            tensors[k] = repl[k]
        save_file(tensors, f"{DST}/{shard}.tmp", metadata=meta)
        os.replace(f"{DST}/{shard}.tmp", f"{DST}/{shard}")
        print("wrote", shard, len(ks), "tensors replaced", flush=True)
        del tensors
    print("DONE", DST)
