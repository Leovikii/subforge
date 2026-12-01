from __future__ import annotations

import re
import unicodedata


def identity(provider: str, number: str, title: str = "") -> dict:
    number = number.strip().lower().lstrip("#")
    if provider == "Bangumi" and re.fullmatch(r"[1-9]\d*", number):
        link = f"https://bgm.tv/subject/{number}"
    elif provider == "IMDb" and re.fullmatch(r"tt\d{7,}", number):
        link = f"https://www.imdb.com/title/{number}/"
    else:
        raise ValueError("请输入有效的 Bangumi 数字编号或 IMDb tt 编号")
    return {"provider": provider, "id": number, "title": title, "url": link}


def normalized(title):
    return " ".join(unicodedata.normalize("NFKC", title or "").casefold().split())


async def search(client, provider, title, omdb=""):
    title = title.strip()
    if not title:
        raise ValueError("请输入作品名称或编号")
    try:
        return [identity(provider, title)]
    except ValueError:
        pass
    headers = {"User-Agent": "SubForge/0.1 (https://github.com/Leovikii/subforge)"}
    if provider == "Bangumi":
        response = await client.post("https://api.bgm.tv/v0/search/subjects", params={"limit": 12},
                                     json={"keyword": title, "filter": {"type": [2]}}, headers=headers, timeout=8)
        response.raise_for_status()
        rows = response.json().get("data", [])
        return [{**identity(provider, str(row["id"]), row.get("name_cn") or row["name"]),
                 "aliases": [row.get("name"), row.get("name_cn")], "year": (row.get("date") or "")[:4]} for row in rows]
    if omdb:
        response = await client.get("https://www.omdbapi.com/", params={"apikey": omdb, "s": title}, headers=headers, timeout=8)
        if not response.is_success:
            raise ValueError("IMDb 搜索服务不可用，请检查 OMDb 设置或手动输入编号")
        return [{**identity(provider, row["imdbID"], row["Title"]), "aliases": [row["Title"]], "year": row.get("Year", "")[:4]}
                for row in response.json().get("Search", [])]
    response = await client.get("https://api.tvmaze.com/search/shows", params={"q": title}, headers=headers, timeout=8)
    response.raise_for_status()
    return [{**identity(provider, row["externals"]["imdb"], row["name"]), "aliases": [row["name"]],
             "year": (row.get("premiered") or "")[:4]} for row in (item["show"] for item in response.json())
            if (row.get("externals") or {}).get("imdb")]


def exact(rows, title, year=None):
    candidates = {row["id"]: row for row in rows if normalized(title) in {normalized(name) for name in row.get("aliases", [])}
                  and (not year or row.get("year") == str(year))}
    return next(iter(candidates.values())) if len(candidates) == 1 else None
