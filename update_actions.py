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
        "max_results": 7,
    },
    # 2. 国内联动、线下展会与云游戏/商业合作
    {
        "topic": "general",
        "query": "无限大 网易 联动 合作 快闪 线下试玩 展台 ChinaJoy BW 文旅 周边",
        "max_results": 7,
    },
    # 3. 海外付费商单雷达（专属归因短链 + #ad / #PR）
    {
        "topic": "general",
        "query": "anantakol.onelink.me OR \"#Ananta\" \"#ad\" OR \"#無限大ANANTA\" \"#PR\" youtube OR tiktok",
        "max_results": 9,
    },
    # 4. 海外自然扩散网红、VTuber 与实机 Reaction
    {
        "topic": "general",
        "query": "ANANTA game YouTube reaction review gameplay preview VTuber influencer 2026 2027",
        "include_domains": ["youtube.com"],
        "max_results": 9,
    },
    # 5. 海外社区细分雷达（Discord / Facebook / Reddit / 官方抽奖）
    {
        "topic": "general",
        "query": "ANANTA NetEase Discord \"facebook.com/ananta.en\" Reddit r/AnantaOfficial giveaway contest event",
        "max_results": 8,
    },
    # 6. 官方公告与展会动态
    {
        "topic": "news",
        "query": "ANANTA NetEase collaboration partnership NVIDIA PlayStation Steam giveaway event",
        "include_domains": ["anantagame.com", "ananta.163.com", "gematsu.com", "ign.com", "ananta.cafe"],
        "max_results": 7,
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
                    "content": (r.get("content") or "")[:1200],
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
    return (len(ta & tb) / min(len(ta), len(tb))) >= 0.45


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
今天是 {TODAY}。以下是刚刚抓取的关于网易都市开放世界 RPG《无限大（ANANTA，原 Project Mugen）》的原始网页列表（涵盖国内、Discord、Facebook、Reddit、YouTube 网红与 #ad/#PR 商单）：
{json.dumps(raw_results, ensure_ascii=False)}

请从中筛选出**真正属于《无限大》游戏本体的国内外社区动作、联动、官方抽奖与网红视频**（严禁混入“北京楼盘”、“本田无限MUGEN”、“其他游戏”）。
提取 0 到 12 条高价值动作（若无实质新动作则输出 items: []），返回纯 JSON 对象：
规则：
1. region 仅限："domestic"（国内） / "overseas"（海外） / "global"（全球同步）。
2. type 仅限："community"（社区活动/Discord/Facebook/Reddit/转发抽奖/投票） / "collab"（跨界/品牌/硬件/文旅/IP联动） / "influencer"（网红/KOL/UP主/VTuber/媒体试玩或 Reaction 视频） / "offline"（线下试玩/快闪/展会） / "content"（官方PV/预告/商店页/世界观连载）。
3. 如果是 type="influencer"，额外填写：
   - creator: 创作者/频道名（如 "DukTV (43.1万订阅)"）
   - views: 网页中出现的播放量/热度（如 "34.9万"，没写则填 ""）
   - is_sponsored: true/false（仅当原文明确出现 #ad / #PR / #sponsored / paid promotion / anantakol.onelink.me / 激励计划 时填 true，否则填 false）
4. date 取实际发布日期 YYYY-MM-DD（看不出则用 {TODAY}）；若有明确截止日期填 end_date，否则填 ""。
5. summary 必须采用两段式：`核心事实（具体数据、活动玩法、平台或视频核心观点）。💡 策略拆解：一句话点破其营销目的、目标受众或转化意图。`
6. 所有 url 必须原封不动使用原始列表中的 url，严禁编造或修改。

输出格式：
{{
  "items": [
    {{
      "id": "ananta-action-{TODAY}-01",
      "date": "{TODAY}",
      "end_date": "",
      "region": "overseas",
      "type": "influencer",
      "creator": "频道名",
      "views": "播放量",
      "is_sponsored": true,
      "platforms": ["YouTube"],
      "title": "一句话具体标题",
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
            {"role": "system", "content": "你是专注于二次元与开放世界大作的游戏市场营销分析师，擅长识别海外付费商单（#ad/#PR/onelink）与社区动态，严格过滤无关内容，只输出合法 JSON 对象。"},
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
        data = {"updated_at": TODAY, "launch_date": "2027-01-15", "community_channels": [], "items": []}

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
        if item.get("type") == "influencer":
            item["is_sponsored"] = bool(item.get("is_sponsored", False))

        if all(s["url"] in seen_urls for s in clean_srcs):
            continue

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
    # 原样保留 community_channels 官方阵地配置
    data.setdefault("community_channels", [])

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"更新完成：抓取 {len(raw_results)} 条，新增 {added} 条，合并来源 {merged} 条，总计 {len(existing)} 条。")


if __name__ == "__main__":
    main()
