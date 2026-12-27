"""Local, non-installing Magpie privacy review. No bridge, settings or message access."""
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
API = "https://api.github.com/repos/yetone/magpie"
HF = "https://huggingface.co/api/models/QuantumNous/astrlink-guard"
REVIEWED = "v0.1.7860"
TREES = {"pii":"9d540bb4a3a566ba50c4f504b9e815c9ac0202c0",
         "redact":"b724e5951eeabb757de52fadc8b1c4cb85c825d2"}
GUARD = "7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4"


def get(url):
    req = urllib.request.Request(url,headers={"User-Agent":"local-guard-followup/1","Accept":"application/json"})
    with urllib.request.urlopen(req,timeout=23) as f:
        if not f.geturl().startswith(("https://api.github.com/","https://huggingface.co/")):
            raise ValueError("redirect")
        data = f.read(2500001)
        if len(data)>2500000:
            raise ValueError("oversize")
        return json.loads(data)


def sha(value):
    if not re.fullmatch("[0-9a-f]{40}",value):
        raise ValueError("bad revision")
    return value


def relevant(tree):
    response = get(API+"/git/trees/"+sha(tree)+"?recursive=1")
    if response.get("truncated") is not False:
        raise ValueError("truncated")
    return {t["path"]:sha(t["sha"]) for t in response["tree"]
            if t["type"]=="blob" and re.fullmatch(r"[a-zA-Z_0-9./-]{1,150}",t["path"])
            and t["path"].endswith((".go",".json",".md",".c",".h"))}


def inspect():
    tag = get(API+"/releases/latest")["tag_name"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",tag):
        raise ValueError("bad tag")
    upstream = get(API+"/contents/internal?ref="+tag)
    trees = {i["name"]:sha(i["sha"]) for i in upstream if i["type"]=="dir" and i["name"] in TREES}
    model = get(HF)
    revision = sha(model["sha"])
    license_id = str(model.get("cardData",{}).get("license","unknown"))
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,45}",license_id):
        license_id = "unknown"
    files = []
    for key,old in TREES.items():
        if key not in trees:
            files.append(key+"/[moved]")
        elif trees[key]!=old:
            a,b = relevant(old),relevant(trees[key])
            changed = sorted(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k))
            files.extend(key+"/"+k for k in (changed or ["[other]"]))
    return dict(tag=tag,trees=trees,guard=revision,license=license_id,files=files)


def advice(r):
    notes = []
    if r["guard"]!=GUARD or r["license"]!="apache-2.0":
        notes.append("模型或许可变化。先查许可证、分词偏移、标签和文件摘要，独立复跑脱敏与保留用例。")
    names = " ".join(r["files"]).lower()
    for regex,note in (
            ("npu|level.?zero|device|coreml","核对设备自检和故障回退，测相同输入的 CPU 与 NPU 标签差异。"),
            ("cache|memo","核对缓存键、换账号和过期销毁，不能保存原文。"),
            ("name|person|chinese|zh_|nickname","补测中文称呼、歧义普通词、分句内外的重复人名。"),
            ("address|date|model|context|redact/","复测教室和住址、公开日期和证件日期混写的情况。"),
            ("guard|token|window|span","核对长文交界、字符偏移、输出标签和合并规则。")):
        if re.search(regex,names):
            notes.append(note)
    if names and not notes:
        notes.append("人工对照隐私模块的上游差异，先在隔离副本验收。")
    return notes


def publish(name,body):
    target = HERE/name
    if target.is_symlink() or target.exists() and (not target.is_file() or target.stat().st_nlink!=1):
        raise ValueError("unsafe destination")
    with tempfile.NamedTemporaryFile(dir=HERE,delete=False,mode="w",encoding="utf8") as f:
        f.write(body)
    os.replace(f.name,target)


def main():
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        r = inspect()
        notes = advice(r)
        report = [f"# 喜鹊本地隐私跟进  {now}", "",f"对照版本 {REVIEWED} → {r['tag']}。",
                  f"Guard 修订为 {r['guard']}，标注许可 {r['license']}。", ""]
        if notes:
            report += ["## 需要复核", *["- "+x for x in notes], "",
                f"上游比较 https://github.com/yetone/magpie/compare/{REVIEWED}...{r['tag']}",
                "",*["- "+x for x in r["files"][:80]]]
        else:
            report.append("隐私处理目录、Guard 修订和许可与已审核版本一致。")
        report += ["","本任务只读公开信息。候选改进需单独比较、测试和验收。"]
        publish("latest.md","\n".join(report)+"\n")
        if notes:
            ident = hashlib.sha256(json.dumps([r["trees"],r["guard"],r["license"]],sort_keys=True).encode()).hexdigest()[:16]
            p = HERE/("review-"+ident+".md")
            if not p.exists():
                publish(p.name,"\n".join(report)+"\n")
        status=dict(at=now,ok=True,tag=r["tag"],review=bool(notes),files=len(r["files"]))
    except Exception as e:
        status=dict(at=now,ok=False,error=type(e).__name__)
    publish("status.json",json.dumps(status,ensure_ascii=True)+"\n")
    if sys.stdout:
        print(status)
    return 0 if status["ok"] else 1

if __name__=="__main__":
    raise SystemExit(main())
