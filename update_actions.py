import json
import os
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import requests
from openai import OpenAI

NOW_CST = datetime.now(timezone(timedelta(hours=8)))
TODAY = NOW_CST.strftime("%Y-%m-%d")
DATA_PATH = "actions.json"

ALLOWED_HOOK_TAGS = [
    "GTA 6 对比",
    "蜘蛛侠/都市移动",
    "手机端多端",
    "漂移/载具",
    "无抽卡/付费",
    "角色/世界观",
    "隐藏细节/解析",
    "试玩/槽点评测",
    "公测/预约福利",
    "网红人设/玩梗",
    "线下/展会现场",
]

ALLOWED_FORMATS = [
    "预告 Reaction",
    "深度拆解",
    "试玩评测",
    "资讯推介",
    "Shorts",
    "同步直播",
]

QUERIES = [
    # 1. 阿语 YouTube 视频与本土高频钩子（قراند = 海湾口语 GTA，تفحيط = 漂移）
    {
        "topic": "general",
        "time_range": "month",
        "query": 'انانتا OR أنانتا OR "لعبة Ananta" OR "Ananta بالعربي" (قراند OR GTA6 OR تفحيط OR "عالم مفتوح" OR للموبايل OR مراجعة OR "ردة فعل")',
        "include_domains": ["youtube.com"],
        "max_results": 9,
    },
    # 2. 阿语 TikTok / Instagram / 商单与中东区域讨论
    {
        "topic": "general",
        "time_range": "month",
        "query": '("انانتا" OR "أنانتا" OR "ANANTA") ("إعلان" OR "برعاية" OR "ممول" OR "التسجيل المسبق" OR "بدون قاتشا" OR "السعودية" OR "موعد نزول") (tiktok OR instagram OR youtube)',
        "max_results": 8,
    },
    # 3. 全球付费商单雷达（官方归因短链 + #ad / #PR）
    {
        "topic": "general",
        "time_range": "week",
        "query": 'anantakol.onelink.me OR ("#Ananta" "#ad") OR ("#無限大ANANTA" "#PR") youtube OR tiktok OR instagram',
        "max_results": 8,
    },
    # 4. 全球自然扩散网红、VTuber、细节拆解与评测（YouTube / TikTok / IG）
    {
        "topic": "general",
        "time_range": "week",
        "query": "ANANTA game reaction review breakdown details VTuber influencer youtube OR tiktok OR instagram",
        "max_results": 8,
    },
    # 5. 国内社区活动、创作者激励与 UP 主
    {
        "topic": "general",
        "time_range": "week",
        "query": "无限大 网易 B站 UP主 创作者激励 征集 抖音 小红书 微博 抽奖 社区活动",
        "max_results": 6,
    },
    # 6. 国内联动、线下试玩与展会
    {
        "topic": "general",
        "time_range": "week",
        "query": "无限大 网易 联动 合作 快闪 线下试玩 展台 ChinaJoy BW 文旅 周边",
        "max_results": 6,
    },
    # 7. 海外社区细分雷达（Discord / Facebook / Reddit / 官方抽奖）
    {
        "topic": "general",
        "time_range": "week",
        "query": 'ANANTA NetEase Discord "facebook.com/ananta.en" Reddit r/AnantaOfficial giveaway contest event',
        "max_results": 7,
    },
    # 8. 官方公告与合作动态
    {
        "topic": "news",
        "time_range": "week",
        "query": "ANANTA NetEase collaboration partnership NVIDIA PlayStation Steam giveaway event",
        "include_domains": ["anantagame.com", "ananta.163.com", "gematsu.com", "ign.com", "ananta.cafe"],
        "max_results": 6,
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
    "mena": "中东/阿语",
    "domestic": "国内",
    "overseas": "海外",
    "global": "全球同步",
}


def extract_canonical_key(url: str) -> str:
    if not url:
        return ""
    try:
        p = urlparse(url.strip())
        host = p.netloc.lower().replace("www.", "").replace("m.", "")
        path = p.path.rstrip("/")
        qs = parse_qs(p.query)
        if "youtu.be" in host:
            vid = path.lstrip("/").split("/")[0]
            if vid:
                return f"yt:{vid}"
        if "youtube.com" in host:
            if path.startswith("/shorts/"):
                vid = path.split("/shorts/")[1].split("/")[0]
                if vid:
                    return f"yt:{vid}"
            if "v" in qs and qs["v"]:
                return f"yt:{qs['v'][0]}"
        clean_qs = {
            k: v for k, v in qs.items()
            if not k.startswith("utm_") and k not in {"si", "feature", "fbclid", "igshid"}
        }
        new_query = urlencode(sorted((k, v[0]) for k, v in clean_qs.items() if v))
        return urlunparse((p.scheme.lower(), host, path, "", new_query, ""))
    except Exception:
        return url.strip()


def clean_text(val) -> str:
    if not val:
        return ""
    s = str(val).strip()
    s = s.replace("**", "")
    s = re.sub(r"\*([^*\n]+)\*", r"\1", s)
    return s


def extract_tokens(text: str) -> set:
    if not text:
        return set()
    return set(re.findall(r"[\u4e00-\u9fff]{2}|[\u0600-\u06ff]{3,}|[a-zA-Z0-9]{3,}", text.lower()))


def token_overlap(a_text: str, b_text: str) -> float:
    ta = extract_tokens(a_text)
    tb = extract_tokens(b_text)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def search_tavily(api_key: str):
    results = []
    seen_keys = set()
    allowed_urls = set()

    for idx, q in enumerate(QUERIES, start=1):
        payload = {
            "api_key": api_key,
            "query": q["query"],
            "topic": q["topic"],
            "search_depth": "basic",
            "time_range": q.get("time_range", "week"),
            "max_results": q["max_results"],
        }
        if q.get("include_domains"):
            payload["include_domains"] = q["include_domains"]

        try:
            resp = requests.post("https://api.tavily.com/search", json=payload, timeout=30)
            resp.raise_for_status()
            for r in resp.json().get("results", []):
                url = (r.get("url") or "").strip()
                if not url.startswith("https://"):
                    continue
                ckey = extract_canonical_key(url)
                if ckey in seen_keys:
                    continue
                seen_keys.add(ckey)
                allowed_urls.add(url)
                results.append({
                    "title": r.get("title", ""),
                    "url": url,
                    "content": (r.get("content") or "")[:1200],
                })
        except Exception as e:
            print(f"第 {idx} 组查询失败（已跳过）：{e}")

    return results, allowed_urls


def extract_json(text: str):
    match = re.search(r"\{.*\}", text.strip(), re.S)
    if not match:
        raise ValueError("模型未返回合法 JSON")
    return json.loads(match.group(0))


def clean_content_insight(raw):
    if not isinstance(raw, dict):
        return None
    tags = raw.get("hook_tags")
    clean_tags = []
    if isinstance(tags, list):
        for t in tags:
            s = clean_text(t)
            if s and s not in clean_tags:
                clean_tags.append(s)
    fmt = clean_text(raw.get("format"))
    if fmt and fmt not in ALLOWED_FORMATS:
        fmt = "资讯推介"

    obj = {
        "format": fmt,
        "hook_tags": clean_tags[:3],
        "hook": clean_text(raw.get("hook")),
        "audience": clean_text(raw.get("audience")),
        "sentiment": clean_text(raw.get("sentiment")),
        "risk": clean_text(raw.get("risk")),
        "cta": clean_text(raw.get("cta")),
        "mena_tip": clean_text(raw.get("mena_tip")),
    }
    if any(v for k, v in obj.items() if k != "hook_tags") or obj["hook_tags"]:
        return obj
    return None


def is_same_event(a: dict, b: dict) -> bool:
    if a.get("date") != b.get("date") or a.get("type") != b.get("type"):
        return False
    # 网红视频仅在同博主同日且标题高度相似时才合并，防止误合并不同博主的同题材视频
    if a.get("type") == "influencer":
        ca = clean_text(a.get("creator")).lower()
        cb = clean_text(b.get("creator")).lower()
        if not ca or not cb or ca != cb:
            return False
        return token_overlap(a.get("title", ""), b.get("title", "")) >= 0.60
    return token_overlap(a.get("title", ""), b.get("title", "")) >= 0.45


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
今天是 {TODAY}。我们是一家专注**中东市场（沙特/阿联酋/阿语区）的网红营销供应商**，正在追踪网易都市开放世界游戏《无限大（ANANTA，原 Project Mugen）》的全球及阿语市场动作与网红视频内容。

以下是刚刚抓取的原始网页列表（覆盖阿语 YouTube/TikTok/Instagram、全球商单短链、国内活动、Discord/Facebook/Reddit 社区）：
{json.dumps(raw_results, ensure_ascii=False)}

请严格筛选**真正属于《无限大 / ANANTA》游戏本体**的高价值内容（严禁混入北京楼盘、本田无限 MUGEN、其他游戏、纯壁纸垃圾站）。
提取 0 到 14 条（宁缺毋滥），返回纯 JSON 对象：

规则：
1. region 仅限：
   - "mena"（阿语创作者、沙特/阿联酋/中东市场相关）
   - "domestic"（国内）
   - "overseas"（欧美、日韩、东南亚等非中东海外地区）
   - "global"（全球同步）
2. language：填写主要语言（"ar" / "en" / "ja" / "zh" / "fr" / "other"）。
3. type 仅限："influencer" / "community" / "collab" / "offline" / "content"。
4. 若 type == "influencer"，必须额外填写：
   - creator: 频道/博主名（保留原名，如有订阅数可括号附上）
   - views: 原文中出现的播放量或热度（没写填 ""）
   - is_sponsored: true/false（仅当原文明确出现 #ad / #PR / #sponsored / paid promotion / anantakol.onelink.me / إعلان / برعاية / ممول / 激励计划 时填 true）
   - content_insight 对象（严禁使用 `*` 或 `**` 等 Markdown 符号）：
     - format: 必须从 {json.dumps(ALLOWED_FORMATS, ensure_ascii=False)} 中选 1 个
     - hook_tags: 从 {json.dumps(ALLOWED_HOOK_TAGS, ensure_ascii=False)} 中选 1 到 3 个最贴切标签
     - hook: 一句话总结标题与核心卖点抓手
     - audience: 切入的目标受众画像
     - sentiment: "正向期待" / "中性观望" / "争议讨论" / "负向吐槽" 之一
     - risk: 容易引发误解或预期翻车的风险点（没有则写“暂无明显预期风险”）
     - cta: 引导互动或预约转化方式（提问站队 / 短链 / 话题标签 / 纯软种草等）
     - mena_tip: 一句话给出中东阿语博主选人或写 Brief 的改编/避坑建议
5. date 取实际发布日期 YYYY-MM-DD（看不出填 {TODAY}）；若有明确截止日期填 end_date，否则填 ""。
6. 非 influencer 条目的 summary 使用两段式：`核心事实。💡 策略拆解：一句话点破对中东网红投放或选材的参考价值。`
   influencer 条目的 summary 只写精简客观事实即可（洞察放进 content_insight）。
7. 所有 url 必须原封不动使用原始列表中的 url，严禁编造或修改。

输出格式示例：
{{
  "items": [
    {{
      "id": "ananta-action-{TODAY}-01",
      "date": "{TODAY}",
      "end_date": "",
      "region": "mena",
      "language": "ar",
      "type": "influencer",
      "creator": "频道名",
      "views": "",
      "is_sponsored": false,
      "platforms": ["YouTube"],
      "title": "保留原标题（阿语保留阿语）",
      "summary": "客观概括该视频内容与要点。",
      "content_insight": {{
        "format": "资讯推介",
        "hook_tags": ["GTA 6 对比", "手机端多端"],
        "hook": "具体卖点抓手",
        "audience": "目标受众",
        "sentiment": "正向期待",
        "risk": "潜在误导点",
        "cta": "引导方式",
        "mena_tip": "一句话中东 Brief 改编建议"
      }},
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
            {"role": "system", "content": "你是精通中东阿语市场与海外 YouTube/TikTok 投放的游戏网红营销策略师。擅长拆解创作者标题钩子、受众与预期风险，严禁输出 * 或 ** 等 Markdown 符号，只输出合法 JSON 对象。"},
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
    seen_keys = {
        extract_canonical_key(s["url"])
        for it in existing
        for s in it.get("sources", [])
        if isinstance(s, dict) and s.get("url")
    }

    added = 0
    merged = 0
    for item in new_items:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        clean_srcs = [
            {"name": clean_text(s.get("name") or "查看原文"), "url": str(s.get("url") or "").strip()}
            for s in (item.get("sources") or [])
            if isinstance(s, dict) and str(s.get("url") or "").strip() in allowed_urls
        ][:3]
        if not clean_srcs:
            continue

        item["title"] = clean_text(item.get("title"))
        item["summary"] = clean_text(item.get("summary"))
        item["sources"] = clean_srcs
        item["region"] = item.get("region") if item.get("region") in REGION_LABELS else "overseas"
        item["region_label"] = REGION_LABELS[item["region"]]
        item["type"] = item.get("type") if item.get("type") in TYPE_LABELS else "content"
        item["type_label"] = TYPE_LABELS[item["type"]]
        if not isinstance(item.get("platforms"), list):
            item["platforms"] = []

        if item["type"] == "influencer":
            item["creator"] = clean_text(item.get("creator"))
            item["views"] = clean_text(item.get("views"))
            item["is_sponsored"] = bool(item.get("is_sponsored", False))
            ins = clean_content_insight(item.get("content_insight"))
            if ins:
                item["content_insight"] = ins
            else:
                item.pop("content_insight", None)

        src_keys = [extract_canonical_key(s["url"]) for s in clean_srcs]
        if all(k in seen_keys for k in src_keys):
            continue

        # 优先尝试回填先前无直链的预置阿语样本卡片
        empty_src_hit = next(
            (
                ex for ex in existing
                if not ex.get("sources") and token_overlap(ex.get("title", ""), item.get("title", "")) >= 0.55
            ),
            None,
        )
        if empty_src_hit:
            empty_src_hit["sources"] = clean_srcs
            if item.get("creator") and "待抓取" in str(empty_src_hit.get("creator", "")):
                empty_src_hit["creator"] = item["creator"]
            if item.get("views") and empty_src_hit.get("views") == "待抓取":
                empty_src_hit["views"] = item["views"]
            for k in src_keys:
                seen_keys.add(k)
            merged += 1
            continue

        hit = next((ex for ex in existing if is_same_event(ex, item)), None)
        if hit:
            hit_keys = {extract_canonical_key(s["url"]) for s in hit.get("sources", []) if s.get("url")}
            for s in clean_srcs:
                ck = extract_canonical_key(s["url"])
                if ck not in hit_keys and len(hit.get("sources", [])) < 3:
                    hit["sources"].append(s)
                    hit_keys.add(ck)
                    seen_keys.add(ck)
            merged += 1
        else:
            existing.insert(0, item)
            for k in src_keys:
                seen_keys.add(k)
            added += 1

    existing.sort(key=lambda x: x.get("date", ""), reverse=True)
    data["updated_at"] = TODAY
    data["items"] = existing
    data.setdefault("community_channels", [])

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"更新完成：抓取 {len(raw_results)} 条，新增 {added} 条，合并/回填 {merged} 条，总计 {len(existing)} 条。")


if __name__ == "__main__":
    main()
