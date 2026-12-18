"""用独立标定和验收数据检查沿轨相对位移。无设备通信。"""
import csv
import math
import sys
from pathlib import Path


def evaluate(rows):
    samples = []
    for line, row in enumerate(rows, 2):
        try:
            kind = row["用途"].strip()
            p = int(row["结束脉冲"]) - int(row["起始脉冲"])
            s = float(row["实测位移mm"])
            if kind not in ("标定", "验收") or not math.isfinite(s) or p*s <= 0:
                raise ValueError("用途或位移方向有误")
            if row["期间无清零或溢出"].strip() != "是":
                raise ValueError("计数连续性未确认")
            target = float(row["目标位移mm"]) if kind == "验收" else None
            if target is not None and (not math.isfinite(target) or target*s <= 0):
                raise ValueError("目标位移有误")
            samples.append((line, p, s, target))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"第 {line} 行数据无效，{exc}") from exc
    cal = [(p,s) for _,p,s,t in samples if t is None]
    if not cal:
        raise ValueError("请填写至少一行独立标定数据")
    k = sum(p*s for p,s in cal)/sum(s*s for _,s in cal)
    return k, [(i,p/k,s-t,s-p/k) for i,p,s,t in samples if t is not None]


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).with_name("标定与验收.csv")
    try:
        with path.open(encoding="utf-8-sig",newline="") as f:
            k, tests = evaluate(csv.DictReader(f))
    except (ValueError,OSError) as exc:
        raise SystemExit(str(exc))
    print(f"标定系数 {k:.6f} pulse/mm")
    for i,est,err,res in tests:
        print(f"第{i}行 指令估算 {est:.3f} mm，实测减目标 {err:+.3f} mm，实测减估算 {res:+.3f} mm")
    if tests:
        worst=max(abs(t[2]) for t in tests)
        print(f"已测 {len(tests)} 次，最大绝对误差 {worst:.3f} mm，"+("样本均在 ±10 mm 内" if worst<=10 else "存在超差样本"))
    else:
        print("尚未提供独立验收数据")
