#!/usr/bin/env python3
"""
Клиент для выгрузки статистики из SCAN analytics (api.lk.scananalytics.ru)
по проекту ВБ Лина (school_id=641) на стандартной библиотеке Python.

Использование:
  1. Скопируй .env.example -> .env и впиши SCAN_LOGIN и SCAN_PASSWORD.
  2. Тестовая выгрузка ВК за период:
     python3 scan_client.py --from 2026-12-01 --to 2026-12-29 --only-vk
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
RAW_DIR = BASE_DIR / "raw"

API_BASE = "https://api.lk.scananalytics.ru/api"

DEFAULT_METRICS = [
    "regs_count",
    "users_count",
    "orders_count",
    "orders_sum",
    "payments_count",
    "payments_sum",
    "orders_to_forders_converse",
    "user_to_buyer_converse",
]

DEFAULT_GROUPINGS = [
    "reg_utm_source",
    "reg_utm_medium",
    "reg_utm_campaign",
    "reg_utm_term",
    "reg_url",
]


def load_env(path: Path = ENV_PATH) -> dict:
    env = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def api_post(path: str, payload: dict, token: str | None = None, pathname: str = "/users/universal") -> dict:
    url = f"{API_BASE}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://lk.scananalytics.ru",
        "Referer": "https://lk.scananalytics.ru/",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        "Pathname": pathname,
    }
    if token:
        headers["Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} on {path}: {err_body[:500]}") from e


def login_and_get_token(login: str, password: str) -> str:
    fingerprint = hashlib.sha256(f"agency-dashboard:{login}".encode("utf-8")).hexdigest()[:32]
    resp = api_post(
        "/auth/login",
        {"login": login, "password": password, "fingerprint": fingerprint},
        token=None,
        pathname="/login",
    )
    # Возможные места хранения токена в ответе SCAN
    token = (
        resp.get("token")
        or (resp.get("data") or {}).get("token")
        or resp.get("access_token")
        or (resp.get("data") or {}).get("access_token")
    )
    if not token:
        safe_keys = list(resp.keys()) if isinstance(resp, dict) else type(resp).__name__
        raise RuntimeError(f"Не удалось найти token в ответе /auth/login (ключи: {safe_keys})")
    return token


def fetch_table_flat(
    token: str,
    date_from: str,
    date_to: str,
    groupings: list[str],
    metrics: list[str],
    filters: list | None = None,
    attribution: dict | None = None,
) -> dict:
    payload = {
        "period": {"start": date_from, "end": date_to},
        "filters": filters or [],
        "attribution": attribution or {"attribution": ["1"], "type_applications": ["2"]},
        "groupings_names": groupings,
        "metrics_names": metrics,
        "expanded_ids": [],
        "flat_mode": True,
    }
    return api_post("/filter/table", payload, token=token)


def fetch_table_tree(
    token: str,
    date_from: str,
    date_to: str,
    groupings: list[str],
    metrics: list[str],
    only_vk: bool = False,
    max_depth: int | None = None,
) -> list[dict]:
    """
    Рекурсивный обход дерева /api/filter/table через expanded_ids
    (запасной вариант, если flat_mode возвращает только верхний уровень).
    """
    depth_limit = max_depth or len(groupings)
    results = []

    def walk(expanded_ids: list[str], path_vals: list[str]):
        level = len(path_vals)
        payload = {
            "period": {"start": date_from, "end": date_to},
            "filters": [],
            "attribution": {"attribution": ["1"], "type_applications": ["2"]},
            "groupings_names": groupings,
            "metrics_names": metrics,
            "expanded_ids": expanded_ids,
            "flat_mode": False,
        }
        resp = api_post("/filter/table", payload, token=token)
        rows = resp.get("rows") or []
        for row in rows:
            val = str(row.get("group", "") or "")
            if level == 0 and only_vk and not val.lower().startswith("vk"):
                continue
            cur_path = path_vals + [val]
            if level + 1 >= depth_limit:
                rec = {groupings[i]: cur_path[i] for i in range(len(cur_path))}
                for m in metrics:
                    rec[m] = row.get(m, 0)
                results.append(rec)
            else:
                row_id = str(row.get("id", ""))
                if row_id:
                    time.sleep(0.05)
                    walk(expanded_ids + [row_id], cur_path)

    walk([], [])
    return results


# Маппинг ВК / ОК: utm_term -> Таргетолог (подтверждено Артёмом)
VK_TERM_TO_SPEC = {
    "20": "Наташа",
    "29": "Алиса",
    "9": "Алина",
    "17": "Алина",
    "26": "Оля",
    "13": "Аня",
}

# Маппинг reg_title (входная регистрация GC) -> Воронка в дашборде по каналу
TITLE_TO_FUNNEL_BY_CHANNEL = {
    "ВК": {
        'Участник вебинара "Менеджер WILDBERRIES"': "Сенлер",
        'Участник вводного урока "Менеджер WILDBERRIES"': "Сайт",
        'Участник вводного урока "Стажировка менеджера Wildberries"': "ВБ менеджер старт",
    },
    "Яндекс": {
        'Участник вводного урока "Менеджер WILDBERRIES"': "Сайт",
        'Участник вводного урока "Стажировка менеджера Wildberries"': "ВБ менеджер (стажировка)",
    },
    "ОК": {
        'Участник вводного урока "Менеджер WILDBERRIES"': "Сайт",
        'Участник вводного урока "Стажировка менеджера Wildberries"': "ВБ менеджер (стажировка)",
    },
}

WEEKS_BY_MONTH = {
    "2026-11": [
        {"id": "2026-11-01-08", "label": "01.11–08.11", "start": "2026-11-01", "end": "2026-11-08", "month": "2026-11"},
        {"id": "2026-11-09-15", "label": "09.11–15.11", "start": "2026-11-09", "end": "2026-11-15", "month": "2026-11"},
        {"id": "2026-11-16-22", "label": "16.11–22.11", "start": "2026-11-16", "end": "2026-11-22", "month": "2026-11"},
        {"id": "2026-11-23-30", "label": "23.11–30.11", "start": "2026-11-23", "end": "2026-11-30", "month": "2026-11"},
    ],
    "2026-12": [
        {"id": "2026-12-w1", "label": "Неделя 1 (01.12–06.12)", "start": "2026-12-01", "end": "2026-12-06", "month": "2026-12"},
        {"id": "2026-12-w2", "label": "Неделя 2 (07.12–13.12)", "start": "2026-12-07", "end": "2026-12-13", "month": "2026-12"},
        {"id": "2026-12-w3", "label": "Неделя 3 (14.12–20.12)", "start": "2026-12-14", "end": "2026-12-20", "month": "2026-12"},
        {"id": "2026-12-w4", "label": "Неделя 4 (21.12–27.12)", "start": "2026-12-21", "end": "2026-12-27", "month": "2026-12"},
        {"id": "2026-12-w5", "label": "Неделя 5 (28.12–31.12)", "start": "2026-12-28", "end": "2026-12-31", "month": "2026-12"},
    ],
}


def resolve_channel_and_spec(src: str, term: str) -> tuple[str | None, str | None]:
    s = src.lower()
    if s.startswith("vk"):
        return "ВК", VK_TERM_TO_SPEC.get(term)
    if s.startswith("yandex"):
        return "Яндекс", "Андрей"
    if s.startswith("ok"):
        return "ОК", VK_TERM_TO_SPEC.get(term)
    return None, None


def sync_scan_weekly(token: str, months: list[str], out_path: Path, allowed_channels: set[str] | None = None) -> dict:
    """Выгружает выбранные месяцы по неделям из SCAN для ВК, Яндекс и ОК (reg_utm_source x reg_utm_term x reg_title)."""
    from collections import defaultdict

    allowed = allowed_channels or {"ВК", "Яндекс", "ОК"}
    weeks_out = []
    target_weeks = []
    for mo in months:
        target_weeks.extend(WEEKS_BY_MONTH.get(mo, []))

    for w in target_weeks:
        print(f"  -> {w['month']} | {w['label']} ({w['start']} .. {w['end']})...")
        resp = fetch_table_flat(
            token,
            w["start"],
            w["end"],
            ["reg_utm_source", "reg_utm_term", "reg_title"],
            DEFAULT_METRICS,
        )
        raw_rows = resp.get("rows") or []

        agg = defaultdict(lambda: {
            "web_regs": 0.0,
            "mk_regs": 0.0,
            "watched_60": 0.0,
            "orders": 0.0,
            "sales": 0.0,
            "revenue": 0.0,
        })
        depth_by_ch_spec = defaultdict(lambda: {"mk_wb": 0.0, "w60_wb": 0.0, "w60_stage": 0.0})

        for r in raw_rows:
            parts = str(r.get("group") or "").split(" > ", 2)
            if len(parts) < 3:
                continue
            src, term, title = parts[0].strip(), parts[1].strip(), parts[2].strip()
            channel, spec = resolve_channel_and_spec(src, term)
            if not channel or channel not in allowed or not spec:
                continue

            users = float(r.get("users_count") or 0)
            orders = float(r.get("orders_count") or 0)
            sales = float(r.get("payments_count") or 0)
            rev = float(r.get("payments_sum") or 0)

            funnel = TITLE_TO_FUNNEL_BY_CHANNEL.get(channel, {}).get(title)
            if funnel:
                b = agg[(channel, funnel, spec)]
                b["web_regs"] += users
                b["orders"] += orders
                b["sales"] += sales
                b["revenue"] += rev
            elif title == "Менеджер WILDBERRIES - с нуля до результата":
                depth_by_ch_spec[(channel, spec)]["mk_wb"] += users
            elif title == "Прошел 60% курса WB":
                depth_by_ch_spec[(channel, spec)]["w60_wb"] += users
            elif title == "Прошел 60% курса (Стажировка)":
                depth_by_ch_spec[(channel, spec)]["w60_stage"] += users

        for (channel, spec), d_vals in depth_by_ch_spec.items():
            stage_fn = "ВБ менеджер старт" if channel == "ВК" else "ВБ менеджер (стажировка)"
            if d_vals["w60_stage"] > 0 and (channel, stage_fn, spec) in agg:
                agg[(channel, stage_fn, spec)]["watched_60"] += round(d_vals["w60_stage"], 2)
            wb_funnels = [fn for fn in ("Сенлер", "Сайт") if (channel, fn, spec) in agg]
            tot_u = sum(agg[(channel, fn, spec)]["web_regs"] for fn in wb_funnels)
            if tot_u > 0:
                for fn in wb_funnels:
                    share = agg[(channel, fn, spec)]["web_regs"] / tot_u
                    agg[(channel, fn, spec)]["mk_regs"] += round(d_vals["mk_wb"] * share, 2)
                    agg[(channel, fn, spec)]["watched_60"] += round(d_vals["w60_wb"] * share, 2)

        for (channel, funnel, spec), m in sorted(agg.items()):
            weeks_out.append({
                "period_id": w["id"],
                "period_label": w["label"],
                "start_date": w["start"],
                "end_date": w["end"],
                "month": w["month"],
                "channel": channel,
                "funnel": funnel,
                "specialist": spec,
                "web_regs": round(m["web_regs"], 2),
                "mk_regs": round(m["mk_regs"], 2),
                "watched_60": round(m["watched_60"], 2),
                "orders": round(m["orders"], 2),
                "sales": round(m["sales"], 2),
                "revenue": round(m["revenue"], 2),
            })

    payload = {
        "source": "scan_analytics",
        "school_id": 641,
        "months": months,
        "channels": sorted(allowed),
        "records": weeks_out,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main():
    parser = argparse.ArgumentParser(description="Выгрузка отчёта из SCAN analytics по API")
    parser.add_argument("--sync-all", action="store_true", help="Выгрузить ноябрь и декабрь по ВК, Яндексу и ОК для дашборда")
    parser.add_argument("--sync-vk", action="store_true", help="Выгрузить ноябрь и декабрь по ВК для дашборда")
    parser.add_argument("--sync-dec-vk", action="store_true", help="Выгрузить только декабрь по ВК для дашборда")
    parser.add_argument("--from", dest="date_from", help="Дата начала YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", help="Дата конца YYYY-MM-DD")
    parser.add_argument(
        "--groupings",
        default=",".join(DEFAULT_GROUPINGS),
        help="Список группировок через запятую",
    )
    parser.add_argument("--only-vk", action="store_true", help="Оставить только источники ВК (vk*)")
    parser.add_argument("--tree", action="store_true", help="Принудительно обходить дерево вместо flat_mode")
    parser.add_argument("--out", default=str(RAW_DIR / "scan_vk_test.json"), help="Куда сохранить JSON")
    args = parser.parse_args()

    env = load_env()
    login = os.environ.get("SCAN_LOGIN") or env.get("SCAN_LOGIN")
    password = os.environ.get("SCAN_PASSWORD") or env.get("SCAN_PASSWORD")
    if not login or not password or login == "your_email@example.com":
        print("ОШИБКА: заполни SCAN_LOGIN и SCAN_PASSWORD в файле .env (шаблон лежит в .env.example).", file=sys.stderr)
        sys.exit(2)

    print("1. Авторизация в SCAN analytics...")
    token = login_and_get_token(login, password)
    print("   OK, токен получен.")

    if args.sync_all or args.sync_vk or args.sync_dec_vk:
        months = ["2026-12"] if args.sync_dec_vk else ["2026-11", "2026-12"]
        if args.sync_all:
            channels = {"ВК", "Яндекс", "ОК"}
            out_path = RAW_DIR / "scan_weekly.json"
        else:
            channels = {"ВК"}
            out_path = RAW_DIR / "scan_vk_weekly.json"
        print(f"2. Выгрузка из SCAN за {months} по каналам {sorted(channels)}...")
        data = sync_scan_weekly(token, months, out_path, allowed_channels=channels)
        recs = data["records"]
        print(f"3. Готово! Сохранено {len(recs)} недельных записей -> {out_path}")
        for ch in sorted(channels):
            for mo in months:
                mr = [r for r in recs if r["month"] == mo and r["channel"] == ch]
                if not mr:
                    continue
                print(
                    f"   {ch:6s} | {mo}: юзеры={sum(r['web_regs'] for r in mr):,.0f} | "
                    f"заказы={sum(r['orders'] for r in mr):,.0f} | "
                    f"оплаты={sum(r['sales'] for r in mr):,.0f} | "
                    f"выручка={sum(r['revenue'] for r in mr):,.0f} ₽"
                )
        return

    if not args.date_from or not args.date_to:
        parser.error("Укажи --sync-vk, --sync-dec-vk либо --from и --to")

    groupings = [g.strip() for g in args.groupings.split(",") if g.strip()]
    print(f"2. Запрос отчёта за {args.date_from} .. {args.date_to} | группировки: {groupings}")

    if args.tree:
        rows = fetch_table_tree(token, args.date_from, args.date_to, groupings, DEFAULT_METRICS, only_vk=args.only_vk)
        out_data = {
            "mode": "tree",
            "period": {"start": args.date_from, "end": args.date_to},
            "groupings": groupings,
            "only_vk": args.only_vk,
            "count": len(rows),
            "rows": rows,
        }
    else:
        resp = fetch_table_flat(token, args.date_from, args.date_to, groupings, DEFAULT_METRICS)
        rows = resp.get("rows") or []
        if args.only_vk:
            filtered = []
            for r in rows:
                src = str(r.get("reg_utm_source") or r.get("group") or "").lower()
                if src.startswith("vk"):
                    filtered.append(r)
            rows = filtered
        out_data = {
            "mode": "flat",
            "period": {"start": args.date_from, "end": args.date_to},
            "groupings": groupings,
            "only_vk": args.only_vk,
            "count": len(rows),
            "total": resp.get("total"),
            "rows": rows,
        }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"3. Сохранено {out_data['count']} строк -> {out_path}")

    if rows:
        print("\nПример первых 5 строк:")
        for r in rows[:5]:
            print(" ", json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
