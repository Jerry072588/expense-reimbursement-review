"""Run the reimbursement skill on UTF-8 evidence and policy JSON."""

import argparse
from decimal import Decimal
import json
from pathlib import Path

from .engine import review
from .report import render_report


def _unique_object(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError(f"JSON 字段 {name} 出现多次。")
        result[name] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal, object_pairs_hook=_unique_object)


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐行审核费用报销，输出精简的人工审核报告。")
    parser.add_argument("--claim", type=Path, required=True, help="结构化报销证据 JSON")
    parser.add_argument("--rules", type=Path, required=True, help="适用的公司制度规则 JSON")
    parser.add_argument("--refreshed-rules", type=Path, help="针对待复核事项重新提取的规则 JSON")
    parser.add_argument("--report", type=Path, help="人看 Markdown 报告的新文件路径，默认使用标准输出")
    parser.add_argument("--audit-json", type=Path, help="内部检查与规则回查请求的新文件路径")
    args = parser.parse_args(argv)
    paths = [path.resolve() for path in (args.claim, args.rules, args.refreshed_rules, args.report, args.audit_json) if path]
    outputs = [path for path in (args.report, args.audit_json) if path]
    if len(paths) != len(set(paths)) or any(path.exists() for path in outputs):
        parser.error("输出必须使用不同于输入及已有文件的新路径。")
    if any(not path.parent.is_dir() for path in outputs):
        parser.error("输出路径的父目录需已存在。")
    try:
        result = review(read_json(args.claim), read_json(args.rules),
                        read_json(args.refreshed_rules) if args.refreshed_rules else None)
        report = render_report(result)
        if args.audit_json:
            with args.audit_json.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2, default=str, allow_nan=False)
                stream.write("\n")
        if args.report:
            with args.report.open("x", encoding="utf-8") as stream:
                stream.write(report)
        else:
            print(report, end="")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
