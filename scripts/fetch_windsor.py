"""Busca os dados da Engefel no Windsor.ai e grava em metrics.json.

Painel de crescimento do Instagram, uma aba por perfil:
  * Engefel Ferrovia (@engefelengenharia)
  * Engefel Inc (@engefelinc)

Cada aba mostra o Instagram do perfil (seguidores, visualizações, interações, posts) e as
campanhas de perfil do Meta Ads que levam para ele. A campanha vai para a aba pelo nome:
quem tem "[inc]" no nome é da Inc; o resto é da Ferrovia (ver PROFILES).

Roda no GitHub Actions (.github/workflows/atualizar-dados.yml), de hora em hora.
A chave da API vem do secret WINDSOR_API_KEY. Nunca coloque a chave no código.

Formato de saída (lido pelo index.html):
{
  "updatedAt", "today",
  "account": {"name", "spendCap", "amountSpent", "balance"},   # conta de anúncios inteira, em reais
  "profiles": {
    "<chave>": {
      "label", "username", "followers", "media",
      "followersHistory": {"AAAA-MM-DD": n},            # foto do total de seguidores a cada dia (acumula)
      "daily": {"AAAA-MM-DD": [views, reach, newFollowers, interactions, engaged, viewsNonFollowers]},
      "ads": {"<campanha>": {"AAAA-MM-DD": [spend, impr, profileVisits, thruplays, engagement, videoPlays]}},
      "campaigns": {"<campanha>": {"status", "objective", "budget"}},
      "topAds": {"last7"|"month": [{"campaign","name","visits","thruplays","spend","link","ig","thumb"}]},
      "posts": [{"date","type","caption","link","thumb","views","reach","interactions","saves","shares","follows"}]
    }
  }
}
"""
import glob
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ACCOUNT_ID = "2196652100905596"     # Engefel — Meta Ads
# Ordem = ordem das abas. "match" decide a qual perfil a campanha pertence (nome em minúsculas).
PROFILES = [
    {"key": "ferrovia", "label": "Engefel Ferrovia", "ig": "17841471998376346",
     "username": "engefelengenharia", "match": lambda c: "[inc]" not in c},
    {"key": "inc", "label": "Engefel Inc", "ig": "17841432094513411",
     "username": "engefelinc", "match": lambda c: "[inc]" in c},
]
START_DATE = "2026-09-01"
IG_DAYS = 90                        # janela de dados diários do Instagram buscada a cada hora
TOP_ADS = 6
TOP_POSTS = 12
TZ = timezone(timedelta(hours=-3))  # America/Sao_Paulo
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "metrics.json")
ADS_DIR = os.path.join(ROOT, "assets", "ads")


# --- Retentativa automática: o Windsor.ai às vezes fica lento ou fora do ar por alguns minutos.
# Em vez de falhar na primeira, tenta de novo (até 4 vezes, esperando 30s, 60s e 120s).
# Erros de configuração (chave inválida, campo errado = HTTP 4xx) falham na hora, sem insistir.
_WINDSOR_TENTATIVAS = 4
_WINDSOR_TIMEOUT = 180            # segundos por tentativa
_WINDSOR_ESPERAS = [30, 60, 120]  # pausa entre as tentativas
_WINDSOR_ORCAMENTO = 20 * 60      # no máximo 20 min de retentativas por execução
_windsor_inicio = time.monotonic()


def _windsor_get_json(url):
    for tentativa in range(1, _WINDSOR_TENTATIVAS + 1):
        try:
            with urllib.request.urlopen(url, timeout=_WINDSOR_TIMEOUT) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            temporario = e.code == 429 or e.code >= 500
            if not temporario or tentativa == _WINDSOR_TENTATIVAS:
                raise
            motivo = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if tentativa == _WINDSOR_TENTATIVAS:
                raise
            motivo = type(e).__name__
        espera = _WINDSOR_ESPERAS[min(tentativa - 1, len(_WINDSOR_ESPERAS) - 1)]
        if time.monotonic() - _windsor_inicio + espera > _WINDSOR_ORCAMENTO:
            raise TimeoutError(f"Windsor sem resposta; tempo de retentativa esgotado ({motivo})")
        print(f"::warning::Windsor {motivo} (tentativa {tentativa}/{_WINDSOR_TENTATIVAS}); "
              f"tentando de novo em {espera}s", flush=True)
        time.sleep(espera)


class WindsorError(Exception):
    pass


def windsor(api_key, fields, date_from, date_to, connector="facebook", account=ACCOUNT_ID):
    params = urllib.parse.urlencode({
        "api_key": api_key,
        "date_from": date_from,
        "date_to": date_to,
        "fields": ",".join(fields),
        "select_accounts": account,
    })
    url = f"https://connectors.windsor.ai/{connector}?{params}"
    try:
        payload = _windsor_get_json(url)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:800]
        raise WindsorError(f"{connector} HTTP {e.code}: {body}")
    except Exception as e:
        raise WindsorError(f"{connector} {type(e).__name__}: {e}"[:800])
    rows = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise WindsorError(f"{connector} resposta inesperada: {str(payload)[:500]}")
    return rows


def n(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def profile_of(campaign):
    c = (campaign or "").lower()
    for p in PROFILES:
        if p["match"](c):
            return p["key"]
    return PROFILES[0]["key"]


def save_thumb(url, key):
    """Baixa a miniatura para assets/ads (o link do Meta/Instagram expira em poucos dias)."""
    if not url:
        return None
    url = url.replace("&amp;", "&")
    name = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    existing = glob.glob(os.path.join(ADS_DIR, name + ".*"))
    if existing:
        return "assets/ads/" + os.path.basename(existing[0])
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (painel)"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
            data = resp.read()
    except Exception as e:
        print(f"::warning::miniatura não baixada ({key}): {type(e).__name__}")
        return None
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/avif": "avif",
           "image/gif": "gif"}.get(ctype)
    if not ext:
        if ctype.startswith("video/"):
            return None
        path = urllib.parse.urlparse(url).path.lower()
        ext = next((e for e in ("jpg", "jpeg", "png", "webp", "avif", "gif") if path.endswith("." + e)), "jpg")
    os.makedirs(ADS_DIR, exist_ok=True)
    fn = f"{name}.{ext}"
    with open(os.path.join(ADS_DIR, fn), "wb") as f:
        f.write(data)
    return "assets/ads/" + fn


def load_previous():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def main() -> int:
    api_key = (os.environ.get("WINDSOR_API_KEY") or "").strip()
    if not api_key:
        print("::error::WINDSOR_API_KEY não definido")
        return 1

    prev_out = load_previous()
    today = datetime.now(TZ).date()
    yesterday = today - timedelta(days=1)
    last7 = ((today - timedelta(days=7)).isoformat(), yesterday.isoformat())
    month = (yesterday.replace(day=1).isoformat(), yesterday.isoformat())
    today_s = today.isoformat()
    recent_from = (today - timedelta(days=2)).isoformat()
    ig_from = (today - timedelta(days=IG_DAYS)).isoformat()

    try:
        daily_rows = windsor(api_key,
            ["date", "campaign", "spend", "impressions", "instagram_profile_visits",
             "video_thruplay_watched_actions_video_view", "actions_post_engagement", "actions_video_view"],
            START_DATE, today_s)
        bud_rows = windsor(api_key, ["campaign", "campaign_objective", "campaign_effective_status",
                                     "campaign_daily_budget", "adset_name", "adset_effective_status",
                                     "adset_daily_budget"], recent_from, today_s)
        acc_rows = windsor(api_key, ["account_name", "spend_cap", "amount_spent", "account_balance"],
                           recent_from, today_s)
        ad_fields = ["campaign", "ad_id", "ad_name", "thumbnail_url", "ad_preview_shareable_link",
                     "instagram_permalink_url", "spend", "instagram_profile_visits",
                     "video_thruplay_watched_actions_video_view"]
        ad_rows = {"last7": windsor(api_key, ad_fields, last7[0], last7[1]),
                   "month": windsor(api_key, ad_fields, month[0], month[1])}

        ig = {}
        for p in PROFILES:
            acc = p["ig"]
            ig[p["key"]] = {
                "daily": windsor(api_key, ["date", "views", "reach", "total_interactions",
                                           "accounts_engaged", "views_non_followers"],
                                 ig_from, yesterday.isoformat(), "instagram", acc),
                # "Novos seguidores" só existe para os últimos 30 dias (e para perfis com 100+ seguidores)
                "follow": windsor(api_key, ["date", "follower_count"],
                                  (today - timedelta(days=30)).isoformat(), yesterday.isoformat(),
                                  "instagram", acc),
                "info": windsor(api_key, ["username", "followers_count", "media_count"],
                                recent_from, today_s, "instagram", acc),
                "media": windsor(api_key, ["date", "media_id", "media_type", "media_caption", "media_permalink",
                                           "media_thumbnail_url", "media_url", "media_views", "media_reach",
                                           "media_engagement", "media_saved", "media_shares", "media_follows"],
                                 (today - timedelta(days=60)).isoformat(), today_s, "instagram", acc),
            }
    except WindsorError as e:
        print(f"::error::ERRO Windsor {e}")
        return 1

    if not daily_rows and not any(v["daily"] for v in ig.values()):
        print("Windsor retornou 0 linhas; mantendo metrics.json anterior")
        return 0

    # ---- campanhas por perfil: série diária ----
    pads = {p["key"]: defaultdict(lambda: defaultdict(lambda: [0.0, 0, 0, 0, 0, 0])) for p in PROFILES}
    for r in daily_rows:
        camp, d = r.get("campaign"), r.get("date")
        if not camp or not d:
            continue
        x = pads[profile_of(camp)][camp][d]
        x[0] += n(r.get("spend"))
        x[1] += int(n(r.get("impressions")))
        x[2] += int(n(r.get("instagram_profile_visits")))
        x[3] += int(n(r.get("video_thruplay_watched_actions_video_view")))
        x[4] += int(n(r.get("actions_post_engagement")))
        x[5] += int(n(r.get("actions_video_view")))

    # ---- orçamentos (centavos ÷ 100): CBO = campanha; ABO = soma dos conjuntos ativos ----
    pcamps = {p["key"]: {} for p in PROFILES}
    for r in bud_rows:
        camp = r.get("campaign")
        if not camp:
            continue
        c_on = r.get("campaign_effective_status") == "ACTIVE"
        cbud = n(r.get("campaign_daily_budget")) / 100
        pc = pcamps[profile_of(camp)].setdefault(camp, {
            "status": "ACTIVE" if c_on else (r.get("campaign_effective_status") or ""),
            "objective": r.get("campaign_objective") or "", "budget": 0.0})
        if c_on and r.get("adset_effective_status") == "ACTIVE":
            if cbud:
                pc["budget"] = round(cbud, 2)
            else:
                pc["budget"] = round(pc["budget"] + n(r.get("adset_daily_budget")) / 100, 2)

    acc = acc_rows[0] if acc_rows else {}
    account = {
        "name": acc.get("account_name") or "Engefel",
        "spendCap": round(n(acc.get("spend_cap")) / 100, 2),
        "amountSpent": round(n(acc.get("amount_spent")) / 100, 2),
        "balance": round(n(acc.get("account_balance")) / 100, 2),
    }

    # ---- anúncios (ranking por visitas ao perfil) ----
    keep_files = set()

    def keep(thumb):
        if thumb:
            keep_files.add(os.path.basename(thumb))
        return thumb

    def group_ads(rows, pkey):
        ads = {}
        for r in rows:
            camp, name = r.get("campaign"), r.get("ad_name")
            if not camp or not name or profile_of(camp) != pkey:
                continue
            a = ads.setdefault((camp, name), {"campaign": camp, "name": name, "spend": 0.0, "visits": 0,
                                              "thruplays": 0, "_best": -1, "link": None, "ig": None,
                                              "_thumb": None, "_id": None})
            sp = n(r.get("spend"))
            a["visits"] += int(n(r.get("instagram_profile_visits")))
            a["thruplays"] += int(n(r.get("video_thruplay_watched_actions_video_view")))
            a["spend"] += sp
            if sp > a["_best"]:
                a["_best"] = sp
                a["link"] = r.get("ad_preview_shareable_link") or a["link"]
                a["ig"] = r.get("instagram_permalink_url") or a["ig"]
                a["_thumb"] = r.get("thumbnail_url") or a["_thumb"]
                a["_id"] = r.get("ad_id")
        return list(ads.values())

    def publish(a):
        thumb = keep(save_thumb(a["_thumb"], a["_id"] or (a["campaign"] + a["name"])))
        return {"campaign": a["campaign"], "name": a["name"], "spend": round(a["spend"], 2),
                "visits": a["visits"], "thruplays": a["thruplays"],
                "link": a["link"], "ig": a["ig"], "thumb": thumb}

    prank = lambda xs: sorted([a for a in xs if a["spend"] > 0],
                              key=lambda a: (-a["visits"], -a["thruplays"], a["spend"]))

    # ---- Instagram, por perfil ----
    old_profiles = prev_out.get("profiles") or {}
    profiles = {}
    total_days = 0
    for p in PROFILES:
        k, src = p["key"], ig[p["key"]]
        old_p = old_profiles.get(k) or {}
        ig_days = dict(old_p.get("daily") or {})   # guarda o histórico além da janela da API
        nf_by_day = {r.get("date"): r.get("follower_count") for r in src["follow"] if r.get("date")}
        for r in src["daily"]:
            d = r.get("date")
            if not d:
                continue
            r = dict(r, follower_count=nf_by_day.get(d))
            vals = [None if r.get(f) in (None, "") else int(n(r.get(f)))
                    for f in ("views", "reach", "follower_count", "total_interactions",
                              "accounts_engaged", "views_non_followers")]
            old = ig_days.get(d)
            # "Novos seguidores" vem null fora dos últimos 30 dias: não apaga o valor já guardado.
            if old:
                vals = [o if v is None else v for v, o in zip(vals, old)]
            ig_days[d] = vals
        ig_days = {d: ig_days[d] for d in sorted(ig_days)}
        total_days += len(ig_days)

        info = src["info"][0] if src["info"] else {}
        followers = int(n(info.get("followers_count"))) or (old_p.get("followers") or 0)
        hist = dict(old_p.get("followersHistory") or {})
        if followers:
            hist[today_s] = followers

        posts = []
        for r in src["media"]:
            if not r.get("media_id"):
                continue
            posts.append({
                "id": r["media_id"], "date": r.get("date"), "type": r.get("media_type") or "",
                "caption": (r.get("media_caption") or "").strip().split("\n")[0][:140],
                "link": r.get("media_permalink"),
                "_thumb": r.get("media_thumbnail_url") or (r.get("media_url") if r.get("media_type") not in ("REELS", "VIDEO") else None),
                "views": int(n(r.get("media_views"))), "reach": int(n(r.get("media_reach"))),
                "interactions": int(n(r.get("media_engagement"))), "saves": int(n(r.get("media_saved"))),
                "shares": int(n(r.get("media_shares"))),
                "follows": None if r.get("media_follows") in (None, "") else int(n(r.get("media_follows"))),
            })
        posts.sort(key=lambda x: x["date"] or "", reverse=True)
        posts = posts[:TOP_POSTS * 2]
        for x in posts:
            x["thumb"] = keep(save_thumb(x.pop("_thumb"), "ig" + x.pop("id")))

        ads_out = {}
        for c, days in pads[k].items():
            kept = {d: [round(v[0], 2)] + v[1:] for d, v in sorted(days.items()) if any(v)}
            if kept:
                ads_out[c] = kept

        profiles[k] = {
            "label": p["label"],
            "username": info.get("username") or old_p.get("username") or p["username"],
            "followers": followers,
            "media": int(n(info.get("media_count"))) or old_p.get("media"),
            "followersHistory": hist,
            "daily": ig_days,
            "ads": ads_out,
            "campaigns": pcamps[k],
            "topAds": {key: [publish(a) for a in prank(group_ads(rows, k))[:TOP_ADS]]
                       for key, rows in ad_rows.items()},
            "posts": posts,
        }

    for f in glob.glob(os.path.join(ADS_DIR, "*")):
        if os.path.basename(f) not in keep_files:
            os.remove(f)

    out = {
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "today": today_s,
        "account": account,
        "profiles": profiles,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(daily_rows)} linhas Meta, {total_days} dias de Instagram, "
          + ", ".join(f"{v['username']}: {v['followers']} seguidores" for v in profiles.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
