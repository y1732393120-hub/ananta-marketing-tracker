import json
import os
import re
from datetime import datetime, timezone, timedelta
import requests
from openai import OpenAI

NOW_CST = datetime.now(timezone(timedelta(hours=8)))
TODAY = NOW_CST.strftime("%Y-%m-%d")
DATA_PATH = "actions.json"

QUERIES = [
    # 1. 国内社区活动、激励与网红/UP主
    {
        "topic": "general",
        "query": "无限大 网易 B站 UP主 创作者激励 征集 抖音 小红书 微博 抽奖 社区活动",
        "max_results": 8,
    },
    # 2. 国内联动、线下展会与云游戏/商业合作
    {
        "topic": "general",
        "query": "无限大 网易 联动 合作 快闪 线下试玩 展台 ChinaJoy BW 文旅 周边",
        "max_results": 8,
    },
    # 3. 国内官方公告与游戏媒体动态
    {
        "topic": "general",
        "query": "无限大 网易 活动 公告 公测 联动 营销 宣发",
        "include_domains": ["ananta.163.com", "gamelook.com.cn", "youxiputao.com", "chuapp.com", "yystv.cn", "36kr.com"],
        "max_results": 7,
    },
    # 4. 海外社区活动、网红KOL与创作者合作
    {
        "topic": "news",
        "query": "ANANTA NetEase creator program influencer VTuber YouTube TikTok giveaway contest event community",
        "max_results": 8,
    },
    # 5. 海外跨界联动、展会与官方宣发
    {
        "topic": "general",
        "query": "ANANTA NetEase collaboration partnership NVIDIA AMD PlayStation Steam Tokyo Game Show Gamescom trailer",
        "include_domains": ["anantagame.com", "gematsu.com", "ign.com", "blog.playstation.com", "ananta.cafe"],
        "max_results": 8,
    },
]

TYPE_LABELS = {
    "community": "社区活动",
    "collab": "跨界联动",
    "influencer": "网红/KOL",
    "offline": "线下与展会",
    "content": "官方宣发",
}

REGION_LABELS = {
    "domestic": "国内",
    "overseas": "海外",
    "global": "全球同步",
}


def search_tavily(api_key: str):
    results = []
    seen_urls = set()
    for q in QUERIES:
        payload = {
            "api_key": api_key,
            "query": q["query"],
            "topic": q["topic"],
            "search_depth": "basic",
            "time_range": "week",
            "max_results": q["max_results"],
        }
        if q.get("include_domains"):
            payload["include_domains"] = q["include_domains"]
        resp = requests.post("https://api.tavily.com/search", json=payload, timeout=30)
        resp.raise_for_status()
        for r in resp.json().get("results", []):
            url = (r.get("url") or "").strip()
            if url.startswith("https://") and url not in seen_urls:
                seen_urls.add(url)
                results.append({
                    "title": r.get("title", ""),
                    "url": url,
                    "content": (r.get("content") or "")[:1000],
                })
    return results, seen_urls


def extract_json(text: str):
    match = re.search(r"\{.*\}", text.strip(), re.S)
    if not match:
        raise ValueError("模型未返回合法 JSON")
    return json.loads(match.group(0))


def is_same_event(a: dict, b: dict) -> bool:
    if a.get("date") != b.get("date") or a.get("type") != b.get("type"):
        return False
    ta = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-zA-Z0-9]{3,}", (a.get("title") or "").lower()))
    tb = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-zA-Z0-9]{3,}", (b.get("title") or "").lower()))
    if not ta or not tb:
        return False
    overlap = len(ta & tb) / min(len(ta), len(tb))
    return overlap >= 0.45


def main():
    tavily_key = os.environ.get("TAVILY_API_KEY")
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY")
    if not tavily_key or not deepseek_key:
        raise RuntimeError("请检查 GitHub Secrets 中 TAVILY_API_KEY 和 DEEPSEEK_API_KEY")

    raw_results, allowed_urls = search_tavily(tavily_key)
    if not raw_results:
        print("本次未搜到新的市场动作。")
        return

    prompt = f"""
今天是 {TODAY}。以下是刚刚抓取的关于网易都市开放世界 RPG《无限大（ANANTA，原 Project Mugen）》的原始网页列表：
{json.dumps(raw_results, ensure_ascii=False)}

请从中筛选出**真正属于《无限大》游戏本体的国内外市场动作**（严禁混入“北京楼盘”、“本田无限MUGEN”、“其他游戏”、“纯攻略/谣言水文”）。
提取 0 到 10 条高价值动作（若本周无实质新动作则输出空数组 items: []），返回纯 JSON 对象：
规则：
1. region 仅限："domestic"（国内） / "overseas"（海外） / "global"（全球同步）。
2. type 仅限："community"（社区活动/转发抽奖/投票） / "collab"（跨界/品牌/硬件/文旅/IP联动） / "influencer"（网红/KOL/UP主激励/VTuber/主播直播合作） / "offline"（线下试玩/快闪/展会） / "content"（官方PV/预告/商店页/世界观连载）。
3. date 取事件实际发生或发布日期 YYYY-MM-DD（看不出则用 {TODAY}）；如果活动有明确截止日期，填入 end_date（YYYY-MM-DD），否则填 ""。
4. summary 必须采用两段式：`核心事实（时间/参与方式/联动方/规模）。💡 策略拆解：一句话点破其营销目的、目标受众或转化意图。`
5. 同一场活动若有多篇来源，请合并成一条并将最多 3 个不同链接放入 sources。所有 url 必须与原始列表完全一致，严禁编造。

输出格式：
{{
  "items": [
    {{
      "id": "ananta-action-{TODAY}-01",
      "date": "{TODAY}",
      "end_date": "",
      "region": "domestic",
      "type": "influencer",
      "platforms": ["B站", "抖音"],
      "title": "一句话具体动作标题",
      "summary": "核心事实。💡 策略拆解：一句话策略洞察。",
      "sources": [
        {{"name": "来源名称", "url": "必须与原始列表一致的 https:// 链接"}}
      ]
    }}
  ]
}}
"""

    client = OpenAI(api_key=deepseek_key, base_url="https://api.deepseek.com")
    resp = client.chat.completions.create(
        model="deepseek-chat",
        messages=[
            {"role": "system", "content": "你是专注于二次元与开放世界大作的游戏市场营销分析师，严格过滤无关内容，只输出合法 JSON 对象。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
    )

    parsed = extract_json(resp.choices[0].message.content)
    new_items = parsed.get("items", [])

    if os.path.exists(DATA_PATH):
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"updated_at": TODAY, "launch_date": "2027-01-15", "items": []}

    existing = data.get("items", [])
    seen_urls = {s["url"] for it in existing for s in it.get("sources", []) if s.get("url")}

    added = 0
    merged = 0
    for item in new_items:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        clean_srcs = [
            {"name": str(s.get("name") or "查看原文").strip(), "url": str(s.get("url") or "").strip()}
            for s in (item.get("sources") or [])
            if isinstance(s, dict) and str(s.get("url") or "").strip() in allowed_urls
        ][:3]
        if not clean_srcs:
            continue

        item["sources"] = clean_srcs
        item["region_label"] = REGION_LABELS.get(item.get("region"), "全球同步")
        item["type_label"] = TYPE_LABELS.get(item.get("type"), "官方宣发")
        if not isinstance(item.get("platforms"), list):
            item["platforms"] = []

        # 若全部链接都已收录过，直接跳过
        if all(s["url"] in seen_urls for s in clean_srcs):
            continue

        # 尝试与库内同期同类型活动合并来源
        hit = next((ex for ex in existing if is_same_event(ex, item)), None)
        if hit:
            hit_urls = {s["url"] for s in hit.get("sources", [])}
            for s in clean_srcs:
                if s["url"] not in hit_urls and len(hit["sources"]) < 3:
                    hit["sources"].append(s)
                    hit_urls.add(s["url"])
                    seen_urls.add(s["url"])
            merged += 1
        else:
            existing.insert(0, item)
            for s in clean_srcs:
                seen_urls.add(s["url"])
            added += 1

    existing.sort(key=lambda x: x.get("date", ""), reverse=True)
    data["updated_at"] = TODAY
    data["items"] = existing

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"更新完成：抓取 {len(raw_results)} 条，新增 {added} 条，合并来源 {merged} 条，总计 {len(existing)} 条。")


if __name__ == "__main__":
    main()
