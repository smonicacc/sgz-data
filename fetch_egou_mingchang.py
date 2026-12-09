#!/usr/bin/env python3
"""抓「鹅剧名场面」同频值榜单（微博 wbox 活动 cid=1443，鹅剧分栏 tid=2579）。

真实接口（已实测 2026-12）：
  GET https://dianshi.weibo.com/vote_rank
      ?c=applet&gsid=<游客/会话token>&ts=<时间戳>&current_uid=<uid>
      &version=2&sign=<sha1>&tid=2579&cid=1443[&page=N]

返回 data.list[] 每项关键字段：
  ranking        排名（1..N）        <-- 没有 vote_rank 字段，排名就叫 ranking
  by_vote_num    同频值原始整数      （展示文案 vote_button_below_text 是 "同频值<b>51.7w</b>"）
  name           名场面名
  id             候选 id
  show_data.desc 剧名

注意：sign 与 ts/tid/cid 等参数绑定且有时效，脚本无法自行生成。
所以需要提供一份【有效请求】，三选一：
  python3 fetch_egou_mingchang.py --curl '<抓包 Copy as cURL>'
  python3 fetch_egou_mingchang.py --query 'c=applet&gsid=...&ts=...&sign=...&tid=2579&cid=1443'
  python3 fetch_egou_mingchang.py --json-file resp.json

行为：默认每 120 秒拉一次，并在每个 5 分钟整点（:00/:05/:10…）额外采一次；
      --interval 调常规间隔，--once 只跑一次。
控制台：每个名场面一行 `name:by_vote_num`，每轮结束打印一行 `=======`。
落盘：--jsonl PATH 每轮追加一行 JSON（含 fetched_at / epoch / items）。
"""
import argparse
import datetime
import json
import os
import shlex
import sys
import time
from pathlib import Path

import requests

from collect_once import load_env_file

ROOT = Path(__file__).resolve().parent
VOTE_RANK_URL = "https://dianshi.weibo.com/vote_rank"
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "Weibo (iPhone13,1__weibo__15.10.2__iphone__os17.4_wbox_510_523_1641544_l331zrkexk)"
)
REFERER = "https://wboxservice.com/l331zrkexk/510/page-frame.html"
DEFAULT_HEADERS = {
    "User-Agent": MOBILE_UA,
    "Referer": REFERER,
    "Accept": "application/json,*/*",
}


def http_get(url: str, headers: dict, timeout: int, insecure: bool):
    r = requests.get(url, headers=headers, timeout=timeout, verify=not insecure)
    return r.status_code, r.text


def replay_curl(cmd: str, timeout: int, insecure: bool):
    """回放一条 Copy as cURL 请求，返回 (status, body)。"""
    toks = shlex.split(cmd)
    if toks and toks[0] == "curl":
        toks = toks[1:]
    url, data, method, headers = None, None, None, {}
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in ("-H", "--header"):
            i += 1
            k, _, v = toks[i].partition(":")
            headers[k.strip()] = v.strip()
        elif t in ("-b", "--cookie"):
            i += 1
            headers["Cookie"] = toks[i]
        elif t in ("-A", "--user-agent"):
            i += 1
            headers["User-Agent"] = toks[i]
        elif t in ("--data", "--data-raw", "--data-binary", "--data-ascii", "-d"):
            i += 1
            data = toks[i]
            method = method or "POST"
        elif t in ("-X", "--request"):
            i += 1
            method = toks[i]
        elif t == "--url":
            i += 1
            url = toks[i]
        elif t.startswith("-"):
            pass
        else:
            url = url or t
        i += 1
    if not url:
        raise ValueError("没从 --curl 里解析出 URL")
    r = requests.request(method or "GET", url, headers=headers, data=data,
                         timeout=timeout, verify=not insecure)
    return r.status_code, r.text


def top_items(payload: dict, limit: int):
    """从 /vote_rank 的返回里取前 limit 名。"""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []
    rows = data.get("list") or []
    if not isinstance(rows, list):
        return []

    items = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        name = it.get("name") or (it.get("show_data") or {}).get("desc")
        if not name:
            continue
        show = it.get("show_data") or {}
        items.append({
            "ranking": it.get("ranking"),
            "name": str(name).strip(),
            "by_vote_num": it.get("by_vote_num"),
            "drama": show.get("desc"),
            "id": it.get("id"),
        })

    # ranking 升序；缺 ranking 的用同频值兜底排序放后面
    items.sort(key=lambda x: (x["ranking"] is None,
                              x["ranking"] if x["ranking"] is not None else 0,
                              -(x["by_vote_num"] or 0)))
    return items[:limit]


def build_url(query: str) -> str:
    query = (query or "").strip().lstrip("?")
    return VOTE_RANK_URL + ("?" + query if query else "")


def fetch_items(args):
    """取一次榜单，返回前 N 名列表；失败抛异常。"""
    if args.json_file:
        payload = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
    else:
        if args.curl:
            status, body = replay_curl(args.curl, args.timeout, args.insecure)
        else:
            query = (args.query or os.environ.get("WEIBO_VOTE_QUERY", "")).strip()
            if not query:
                raise RuntimeError(
                    "缺少有效请求：需要 --curl / --query / --json-file，"
                    "或在 .env 设 WEIBO_VOTE_QUERY=..."
                )
            status, body = http_get(build_url(query), DEFAULT_HEADERS, args.timeout, args.insecure)
        if args.dump:
            Path(args.dump).write_text(body, encoding="utf-8")
        if status != 200:
            raise RuntimeError(f"接口返回 {status}：{body[:200]}")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            raise RuntimeError(f"返回不是 JSON，前 200 字：{body[:200]}")

    if isinstance(payload, dict) and payload.get("code") not in (None, 0, 1000):
        raise RuntimeError(f"接口报错 code={payload.get('code')} msg={payload.get('msg')}")
    items = top_items(payload, args.limit)
    if not items:
        raise RuntimeError("没解析出榜单（需 data.list[].ranking/by_vote_num）")
    return items


def append_jsonl(path: str, items: list) -> None:
    rec = {
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "epoch": int(time.time()),
        "items": items,
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def next_five_minute(now: float) -> float:
    """下一个「时钟分钟数为 5 的整数倍」的整点（严格晚于 now）。"""
    cand = datetime.datetime.fromtimestamp(now).replace(
        second=0, microsecond=0
    ) + datetime.timedelta(minutes=1)
    while cand.minute % 5 != 0:
        cand += datetime.timedelta(minutes=1)
    return cand.timestamp()


def main() -> int:
    ap = argparse.ArgumentParser(description="抓「鹅剧名场面」同频值榜前 N 名")
    ap.add_argument("--env-file", default=".env", help="凭据文件（默认 .env，用于 WEIBO_VOTE_QUERY）")
    ap.add_argument("--query", help="vote_rank 的 query 串（c=applet&gsid=...&ts=...&sign=...&tid=2579&cid=1443）")
    ap.add_argument("--curl", help="粘贴一条抓包得到的 /vote_rank 请求（Copy as cURL），原样回放")
    ap.add_argument("--json-file", help="解析本地保存的 /vote_rank 返回 JSON（不联网）")
    ap.add_argument("--limit", type=int, default=5, help="输出前 N 名（默认 5）")
    ap.add_argument("--jsonl", help="把每次快照追加到这个 JSONL 文件（带采集时间戳）")
    ap.add_argument("--dump", help="把接口原始返回存到这个路径")
    ap.add_argument("--timeout", type=int, default=20, help="请求超时秒数（默认 20）")
    ap.add_argument("--insecure", action="store_true", help="关闭 TLS 校验")
    ap.add_argument("--interval", type=int, default=120, help="常规间隔秒数（默认 120，即每 2 分钟）；另在每个 5 分钟整点额外采一次")
    ap.add_argument("--once", action="store_true", help="只跑一次就退出（默认循环）")
    args = ap.parse_args()

    load_env_file(ROOT / args.env_file)

    while True:
        try:
            items = fetch_items(args)
        except KeyboardInterrupt:
            print("已停止。", file=sys.stderr)
            return 0
        except Exception as e:
            print(f"[error] {e}", file=sys.stderr)
            items = None

        if items is not None:
            if args.jsonl:
                append_jsonl(args.jsonl, items)
            for it in items:
                print(f"{it['name']}:{it['by_vote_num']}")
            print("=======")

        if args.once:
            return 0

        try:
            now = time.time()
            # 常规间隔 + 每个 5 分钟整点，两者取更早的
            target = min(now + max(1, args.interval), next_five_minute(now))
            time.sleep(max(0.0, target - now))
        except KeyboardInterrupt:
            print("已停止。", file=sys.stderr)
            return 0


if __name__ == "__main__":
    sys.exit(main())
