"""Tools for the body butler to write SparkyFitness (food, workouts, weight). All are write tools: they can only write for the caller, and the MCP client asks the user to confirm before each run.

They use the read-write key (sparky_client.write_client_for_user) and check before writing:
- Food: date not in the future; calories and the three macros (+ alcohol) roughly add up; optional sugar_g / added_sugar_g /
  fiber_g / sodium_mg (null = unknown) and sugary_drink: sugar / fiber / sodium go into the SparkyFitness food, everything
  (added sugar has no SparkyFitness field) into food_entry_extras (nutrition/extras.py); a same-named food already in the same meal of the same day is treated as a duplicate and skipped
  (only written with allow_duplicates=true). Each entry carries source=body_assistant and a source_id computed from its content, which SparkyFitness uses for idempotency
  (retrying the same entry never writes twice). SparkyFitness requires food entries to hang on a food in the food library, so a custom food is created / reused by content
  (provider_external_id = ba:<content hash>, 1 serving = this portion).
- Workouts: each exercise is first matched against the log's exercise library (ID / name / Chinese and English names and aliases in exercise_meta / the bilingual catalog);
  one the library does not have yet but the catalog does (a shared exercise or the user's own my_N, by the slug search_exercises returns as exercise_id or by an exact
  name / alias) joins the library under its catalog name (match_exercise; FB-26 / FB-28 / FB-29), only a name nobody knows needs create_missing_exercises; a match that is banned
  (marked banned in exercise_meta or 【禁用】 in the SparkyFitness description) rejects the whole call with the reason; the same exercise already logged that day is treated as a duplicate and skipped.
- Weight: an existing different value on the same day is not overwritten (only with overwrite=true), an identical one is skipped.
Edit / delete (issue #30, any source; deletes ask the user first): update_food_entry, update_set, undo_entry (food entry by id or an exact
date + meal + name (+ time) match, workout session, single set, one day's check-in). Every change is logged with before / after values
(writelog.py) and rollback() puts it back. The user also deletes food entries on the Today page (delete_food_entry, not logged).
Dual write (issue #252, flag own_food_store): every write ends with mirror.after_write for the dates it touched, which copies
them from SparkyFitness into Body Engine's own tables (ownstore/); with the flag off it does nothing.
Store (issue #252 phase 4, flag own_food_only): the checks here do not depend on where the records live; every read / write
of a record goes through backend(): SparkyBackend (the SparkyFitness API, unchanged) or ownstore/write.OwnBackend (the own
tables, no SparkyFitness at all) for users whose writes are own only (ownstore/source.only).
"""
import difflib
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

from .. import sparky_client
from ..i18n import L
from ..nutrition import constraint_params as CP, constraints as diet_constraints, extras
from ..ownstore import mirror
from ..records import store as records_store
from ..weightlog import store as weight_store
from . import writelog

SOURCE = "body_assistant"
# source_id of a library exercise made for a catalog exercise: w2w:<slug> (training/plans.ensure_sparky_exercise, log_workout;
# the own user_exercises carry the slug in catalog_slug and read back the same way), bm:<slug> from the first migration script
CATALOG_SOURCE_PREFIXES = ("w2w:", "bm:")
CATALOG_EXERCISE_NOTE = "Watch2Whoop 动作库同步"   # description of a library exercise made for a catalog exercise (as plans.py writes)
CATALOG_CANDIDATE_MIN_RATIO = 0.5   # difflib ratio from which a curated / own catalog name is offered as "did you mean"
MEALS = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snacks": "加餐 / 零食"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_BACKDATE_DAYS = 60


def user_today(conn: psycopg.Connection, user_id: int) -> date:
    tz = conn.execute("SELECT timezone FROM users WHERE id = %s", (user_id,)).fetchone()["timezone"]
    return datetime.now(ZoneInfo(tz)).date()


def check_date(conn, user_id: int, s: str) -> date:
    d = date.fromisoformat(s)
    today = user_today(conn, user_id)
    if d > today:
        raise ValueError(f"日期 {d} 在未来（用户今天是 {today}）；日期是行为发生的那天")
    if (today - d).days > MAX_BACKDATE_DAYS:
        raise ValueError(f"日期 {d} 早于 {MAX_BACKDATE_DAYS} 天前，这么早的记录不能补记")
    return d


def _norm(name: str | None) -> str:
    """For name comparison: strip whitespace, unify full-width brackets, lowercase, drop the "（禁用）" (banned) marker."""
    s = (name or "").replace("（禁用）", "").replace("(禁用)", "")
    s = s.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", "", s).lower()


def _strip_paren(name: str) -> str:
    return re.sub(r"\([^)]*\)$", "", _norm(name))


# ---------------------------------------------------------------- food
def _check_food(item: dict, low_sat_fat: bool = False) -> list[str]:
    """Return warnings; obvious errors raise directly. Added sugar above total sugar is cut to the total sugar (item is
    changed in place) and said so in the warnings: one wrong optional number must not fail the whole entry."""
    kcal = item["calories"]
    p, c, f = item["protein_g"], item["carbs_g"], item["fat_g"]
    alcohol = item.get("alcohol_g") or 0
    for k in ("calories", "protein_g", "carbs_g", "fat_g"):
        if item[k] is None or item[k] < 0:
            raise ValueError(f"{item['food']}：{k} 必须是 ≥ 0 的数")
    if kcal > 4000:
        raise ValueError(f"{item['food']}：{kcal} kcal 太大，确认是不是把一整天或别的单位算进来了")
    est = 4 * p + 4 * c + 9 * f + 7 * alcohol
    if abs(est - kcal) > max(80, 0.25 * kcal):
        raise ValueError(f"{item['food']}：热量 {kcal:g} kcal 和三大营养素算出来的 {est:.0f} kcal "
                         f"（4×蛋白 + 4×碳水 + 9×脂肪 + 7×酒精）差太多，先核对")
    warnings: list[str] = []
    item["added_sugar_g"] = extras.check_optional(item["food"], item, c, clamp_notes=warnings)["added_sugar_g"]
    if item.get("sugary_drink") is not None and not isinstance(item["sugary_drink"], bool):
        raise ValueError(f"{item['food']}：sugary_drink 是 true / false / null")
    if item.get("saturated_fat_g") is not None and item["saturated_fat_g"] > f + 0.5:
        raise ValueError(f"{item['food']}：饱和脂肪不能多于总脂肪")
    if low_sat_fat and item.get("saturated_fat_g") and item["saturated_fat_g"] >= CP.SAT_FAT_ENTRY_WARN_G:
        # only for a user with a low saturated fat constraint (nutrition/constraints.py, issue #76)
        warnings.append(L(f"{item['food']}：饱和脂肪 {item['saturated_fat_g']:g}g，偏高（你设了低饱和脂肪）",
                          f"{item['food']}: saturated fat {item['saturated_fat_g']:g} g, high (you set low saturated fat)"))
    return warnings


def _food_source_id(d: date, item: dict) -> str:
    key = json.dumps([d.isoformat(), item["meal"], item["food"].strip(), item["amount"].strip(), item["calories"],
                      item["protein_g"], item["carbs_g"], item["fat_g"], item.get("time")], ensure_ascii=False)
    return hashlib.sha1(key.encode()).hexdigest()[:20]


def _food_ext_id(it: dict) -> str:
    """The food library key of a food the AI created: its name, portion and nutrition (same food -> same key)."""
    sig_items = [it["food"].strip(), it["amount"].strip(), it["calories"], it["protein_g"], it["carbs_g"], it["fat_g"],
                 it.get("saturated_fat_g"), it.get("alcohol_g")]
    extra = [it.get(f) for f in ("sugar_g", "fiber_g", "sodium_mg")]
    if any(v is not None for v in extra):   # only then: foods created before sugar tracking keep their id
        sig_items += extra
    sig = json.dumps(sig_items, ensure_ascii=False)
    return "ba:" + hashlib.sha1(sig.encode()).hexdigest()[:16]


def _ensure_food(client, it: dict) -> tuple[str, str]:
    """A SparkyFitness food entry must hang on a food in the food library (row-level security). Find a same custom food the butler created earlier by content (name, portion, nutrition);
    if none, create one: 1 serving = this portion, nutrition is the total for this portion. That way changing the portion in the app converts correctly,
    and the same food can be picked directly next time."""
    name, amount = it["food"].strip(), it["amount"].strip()
    ext_id = _food_ext_id(it)
    page = client.get("/foods/foods-paginated", searchTerm=name, foodFilter="mine", currentPage=1, itemsPerPage=100,
                      sortBy="name:asc", providerType="") or {}
    hit = next((f for f in page.get("foods") or [] if f.get("provider_external_id") == ext_id), None)
    if hit is None:
        hit = client.request("POST", "/foods", {k: v for k, v in {
            "name": name, "is_custom": True, "provider_type": "custom", "provider_external_id": ext_id,
            "serving_size": 1, "serving_unit": amount, "calories": it["calories"], "protein": it["protein_g"],
            "carbs": it["carbs_g"], "fat": it["fat_g"], "saturated_fat": it.get("saturated_fat_g"),
            "alcohol_g": it.get("alcohol_g"), "sugars": it.get("sugar_g"), "dietary_fiber": it.get("fiber_g"),
            "sodium": it.get("sodium_mg"), "notes": "身体管家记录饮食时建（营养是估算）"}.items() if v is not None})
    return hit["id"], (hit.get("default_variant") or {})["id"]


def log_food(conn: psycopg.Connection, user_id: int, items: list[dict], allow_duplicates: bool,
             client: sparky_client.SparkyClient | None = None, deduct: bool = True) -> dict:
    """deduct: take what was eaten from the pantry (grocery/pantry_auto.py, issue #104; only when the user's switch is on).
    Quick meals / recipes pass False and deduct their own ingredients per entry."""
    from ..grocery import pantry_auto   # grocery imports assistant
    if not items:
        raise ValueError("items 不能为空")
    checked = []
    warnings: list[str] = []
    low_sat_fat = diet_constraints.for_user(conn, user_id).low_sat_fat
    for it in items:
        it = dict(it)   # _check_food may cut added sugar to total sugar
        if it["meal"] not in MEALS:
            raise ValueError(f"meal 只能是 {', '.join(MEALS)}")
        if it.get("time") and not TIME_RE.match(it["time"]):
            raise ValueError("time 要是 24 小时制 HH:MM")
        if not (it.get("food") or "").strip() or not (it.get("amount") or "").strip():
            raise ValueError("每条都要有 food（吃了什么）和 amount（份量）")
        d = check_date(conn, user_id, it["date"])
        warnings += _check_food(it, low_sat_fat)
        checked.append((d, it))
    be = backend(conn, user_id, client)
    be.prepare_food()
    days: dict[date, list] = {}
    created, skipped, pantry = [], [], []
    for d, it in checked:
        if d not in days:
            days[d] = be.food_day(d)
        dup = next((e for e in days[d] if e.get("meal_type") == it["meal"] and _norm(e.get("food_name")) == _norm(it["food"])),
                   None)
        if dup and not allow_duplicates:
            skipped.append({"date": d.isoformat(), "meal": it["meal"], "food": it["food"], "reason":
                            f"这天{MEALS[it['meal']]}已经有「{dup.get('food_name')}」（{dup.get('calories')} kcal，"
                            f"id {dup['id']}），当作重复没写；确认是另一份就用 allow_duplicates=true 再写"})
            continue
        row = be.create_food(d, it)
        days[d].append(row)
        writelog.record(conn, "food", "create", row["id"], None, row)
        opt = {f: it.get(f) for f in extras.OPTIONAL}
        extras.save(conn, user_id, row["id"], d, opt, it.get("sugary_drink"))   # added sugar has no SparkyFitness field
        if deduct:
            pantry += pantry_auto.deduct_logged(conn, user_id, row["id"], d, it["food"], it["amount"])
        created.append({"id": row["id"], "date": d.isoformat(), "meal": it["meal"], "food": it["food"].strip(),
                        "amount": it["amount"].strip(), "calories": it["calories"], "protein_g": it["protein_g"],
                        "carbs_g": it["carbs_g"], "fat_g": it["fat_g"],
                        **{k: v for k, v in opt.items() if v is not None}})
    if created:
        be.after_write(food=days)
    return {"created": created, "skipped_duplicates": skipped, "warnings": warnings,
            **({"pantry_used": pantry} if pantry else {}),
            "undo": "记错了可以用 undo_sparky_entry(kind=food, date, id) 删掉（扣掉的存货会加回去），改用 update_food_entry"}


def _create_food(client, meal_ids: dict, d: date, it: dict) -> dict:
    amount = it["amount"].strip()
    food_id, variant_id = _ensure_food(client, it)
    body = {"food_id": food_id, "variant_id": variant_id, "quantity": 1, "unit": amount,
            "entry_date": d.isoformat(), "entry_time": it.get("time"),
            "meal_type_id": meal_ids[it["meal"]], "meal_type": it["meal"],
            "notes": it.get("notes"), "source": SOURCE, "source_id": _food_source_id(d, it)}
    return client.request("POST", "/food-entries", {k: v for k, v in body.items() if v is not None})


# ---------------------------------------------------------------- exercise matching
def exercise_index(conn, user_id: int, client) -> dict:
    """The exercise library (SparkyFitness, or the own user_exercises; client may be a backend or a reader) + exercise_meta,
    used for matching and the banned check."""
    own_lib = getattr(client, "library", None)   # a back end has library(); a client object may carry a plain list
    library = own_lib() if callable(own_lib) else sparky_client.exercises(client)
    meta = records_store.list_exercises(conn, user_id)
    try:   # the bilingual catalog (names + aliases): a Chinese everyday name reaches the library entry through it
        from ..training import catalog as tr_catalog
        catalog = tr_catalog.rows_for(conn, user_id)
    except Exception:  # noqa: BLE001  matching still works on the library alone
        catalog = []
    return {"library": library, "by_id": {e["id"]: e for e in library}, "meta": meta, "catalog": catalog,
            "meta_by_app_id": {m["app_exercise_id"]: m for m in meta if m.get("app_exercise_id")}}


def _meta_names(m: dict) -> list[str]:
    return [n for n in (m.get("name_zh"), m.get("name_en"), m.get("exercise_ref"), *(m.get("aliases") or [])) if n]


def banned_reason(idx: dict, name: str, exercise_id: str | None) -> str | None:
    """Whether this exercise is banned: exercise_meta (by ID or name / alias) or 【禁用】 in the SparkyFitness description."""
    metas = [idx["meta_by_app_id"].get(exercise_id)] if exercise_id else []
    if exercise_id:   # search_exercises gives the catalog slug as exercise_id while the exercise is not in the log's library
        metas += [m for m in idx["meta"] if m["exercise_ref"] == exercise_id]
    metas += [m for m in idx["meta"] if any(_norm(n) == _norm(name) for n in _meta_names(m))]
    for m in metas:
        if m and m["status"] == "banned":
            return f"{m['name_zh'] or m['exercise_ref']} 是禁用动作" + (f"：{m['reason']}" if m.get("reason") else "")
    lib = idx["by_id"].get(exercise_id) if exercise_id else None
    if lib and ((lib.get("description") or "").startswith("【禁用】") or "（禁用）" in lib["name"]):
        return f"{lib['name']} 在 SparkyFitness 里标了禁用：{(lib.get('description') or '')[:120]}"
    return None


def _catalog_forms(idx: dict, name: str) -> list[dict]:
    """Catalog rows (training/catalog.py) whose standard name, English name or an alias is this name."""
    from ..training.catalog import norm as cnorm, strip_paren as cstrip
    n, short = cnorm(name), cnorm(cstrip(name))
    out = []
    for r in idx.get("catalog") or []:
        forms = [r["name_zh"], r["name_en"], *(r.get("aliases") or [])]
        names = {cnorm(x) for x in forms if x} | {cnorm(cstrip(x)) for x in forms if x}
        if n in names or (short and short in names):
            out.append(r)
    return out


def _library_for_catalog_row(idx: dict, row: dict) -> list[dict]:
    """The user's library entries that are this catalog exercise: linked by exercise_meta, or named like one of its names."""
    from ..training.catalog import norm as cnorm, strip_paren as cstrip
    ids = {m["app_exercise_id"] for m in idx["meta"] if m.get("app_exercise_id") and m.get("exercise_ref") == row["slug"]}
    refs = {prefix + row["slug"] for prefix in CATALOG_SOURCE_PREFIXES}
    forms = [row["name_zh"], row["name_en"], *(row.get("aliases") or [])]
    names = {cnorm(x) for x in forms if x} | {cnorm(cstrip(x)) for x in forms if x}
    names.discard("")
    return [e for e in idx["library"] if e["id"] in ids or e.get("source_id") in refs
            or cnorm(e["name"]) in names or cnorm(cstrip(e["name"])) in names]


def _closest(idx: dict, queries: list[str], limit: int) -> list[str]:
    """Library names most like the asked name (and the names of the catalog exercise it means), best first."""
    qs = [_norm(q) for q in queries if q]
    scored = []
    for e in idx["library"]:
        forms = {_norm(e["name"]), _strip_paren(e["name"])}
        score = max(difflib.SequenceMatcher(None, q, f).ratio() for q in qs for f in forms if f and q) if qs else 0.0
        scored.append((score, e["name"]))
    scored.sort(key=lambda x: -x[0])
    return [name for _, name in scored[:limit]]


def _library_hits(idx: dict, name: str) -> tuple[list[dict], list[dict]]:
    """Library entries this name means, and the catalog rows it was looked up through (only filled when nothing matched
    directly). Order: name -> exercise_meta name / alias -> name without brackets -> the bilingual catalog (an everyday
    Chinese or English name or alias leads to a catalog exercise, and that one to the library entry)."""
    lib = idx["library"]
    n = _norm(name)
    hits = [e for e in lib if _norm(e["name"]) == n]
    if not hits:
        ids = {m["app_exercise_id"] for m in idx["meta"]
               if m.get("app_exercise_id") and any(_norm(x) == n for x in _meta_names(m))}
        hits = [idx["by_id"][i] for i in ids if i in idx["by_id"]]
    if not hits:
        hits = [e for e in lib if _strip_paren(e["name"]) == _strip_paren(name)]
    rows = []
    if not hits:
        rows = _catalog_forms(idx, name)
        seen = set()
        for r in rows:
            for e in _library_for_catalog_row(idx, r):
                if e["id"] not in seen:
                    seen.add(e["id"])
                    hits.append(e)
    return hits, rows


def _library_candidates(idx: dict, name: str, hits: list[dict], rows: list[dict]) -> list[str]:
    """Names to offer when a name is not exactly one library entry: the several it matched, else the library names that
    contain it, filled up with the most similar ones."""
    lib, n = idx["library"], _norm(name)
    cands = [e["name"] for e in hits] or [e["name"] for e in lib if n and (n in _norm(e["name"]) or _strip_paren(e["name"]) in n)]
    cands = cands[:8]
    if len(cands) < 5 and lib:   # nothing (or little) contains the name: offer the most similar ones instead of an empty list
        queries = [name, *(x for r in rows for x in (r["name_zh"], r["name_en"]))]
        cands += [c for c in _closest(idx, queries, 5) if c not in cands][:5 - len(cands)]
    return cands


def resolve_exercise(idx: dict, name: str, exercise_id: str | None) -> tuple[dict | None, list[str]]:
    """Exercise name -> the exercise in the log's library (SparkyFitness, or the own user_exercises). Returns (exercise or
    None, candidate names). Order: ID -> the steps of _library_hits. An ID the library does not have (a catalog slug, a stale
    ID) does not end the search: the name is tried next. Without a match the candidates are the library names that contain
    the name, filled up with the most similar ones. match_exercise() adds the catalog exercises that are not in the library yet."""
    if exercise_id and (hit := idx["by_id"].get(exercise_id)):
        return hit, []
    hits, rows = _library_hits(idx, name)
    if len(hits) == 1:
        return hits[0], []
    return None, _library_candidates(idx, name, hits, rows)


def _catalog_candidates(idx: dict, name: str, limit: int) -> list[str]:
    """Catalog names like the asked name, for an exercise that is in neither the library nor the catalog: names (or aliases)
    that contain it or are contained in it first, then the most similar among the curated exercises and the user's own ones
    (the imported thousands would only add look-alikes). Best first; curated and own exercises before imported ones."""
    from ..training.catalog import norm as cnorm
    q = cnorm(name)
    if not q:
        return []
    scored: list[tuple[int, int, float, str]] = []
    for r in idx.get("catalog") or []:
        forms = [f for f in (cnorm(x) for x in (r["name_zh"], r["name_en"], *(r.get("aliases") or [])) if x) if f]
        contains = any(q in f or (len(f) >= 2 and f in q) for f in forms)
        ours = r.get("source") in ("curated", "user_custom")
        if not contains and not ours:
            continue
        score = max((difflib.SequenceMatcher(None, q, f).ratio() for f in forms), default=0.0)
        if contains or score >= CATALOG_CANDIDATE_MIN_RATIO:
            scored.append((0 if contains else 1, 0 if ours else 1, -score, r["name_zh"]))
    return list(dict.fromkeys(n for *_, n in sorted(scored)))[:limit]


def _names_catalog_row(row: dict, meta: dict | None, name: str) -> bool:
    """Whether a name is this catalog exercise for a write: its slug, a full name or alias (the user's own names for it
    too), or its standard name with a bracketed note left out on either side ("俯身哑铃飞鸟" for "俯身哑铃飞鸟（肩后束）").
    An alias that only matches without its bracket ("卧推" for the alias "卧推（杠铃）") is a guess: fine for a search,
    not for writing sets under it."""
    from ..training.catalog import norm as cnorm, strip_paren as cstrip
    own = [] if not meta or meta.get("inherited_from") else [meta.get("name_zh"), meta.get("name_en"), *(meta.get("aliases") or [])]
    full = {cnorm(x) for x in (row["slug"], row["name_zh"], row["name_en"], *(row.get("aliases") or []), *own) if x}
    standard = {cnorm(cstrip(x)) for x in (row["name_zh"], row["name_en"]) if x}
    n, short = cnorm(name), cnorm(cstrip(name))
    return bool(n) and (n in full or n in standard or (bool(short) and (short in full or short in standard)))


def match_exercise(conn, user_id: int, idx: dict, name: str, exercise_id: str | None = None) -> dict:
    """What log_workout writes one exercise under, so that whatever search_exercises returns can be logged (FB-26, FB-28,
    FB-29: search knows the whole catalog and the user's own exercises, the log's library only what was logged or planned
    before). Returns {"hit": library exercise or None, "catalog": the catalog exercise (shared, or the user's own my_N) it
    is, or None, "banned": the reason when the user's rules ban that catalog exercise (a variant of a banned exercise
    included), "candidates": names to offer when it stays unknown}. hit None with a catalog row = a known exercise that is
    not in the library yet: log_workout adds it (no create_missing_exercises needed, it is not a new exercise).

    Order: exercise_id as a library ID (also as search's `custom:<id>`) -> exercise_id as a catalog slug -> the name in the
    library (resolve_exercise's steps) -> the name in the catalog (training/catalog.resolve_with_candidates, the resolver
    behind search_exercises / get_exercise: slug, Chinese / English name, alias, the user's own names for it)."""
    from ..training import catalog as tr_catalog
    out = {"hit": None, "catalog": None, "banned": None, "candidates": []}
    ref = str(exercise_id or "").strip()
    row = meta = None
    if ref:
        hit = idx["by_id"].get(ref)
        if hit is None and ref.startswith(tr_catalog.LOG_PREFIX):
            hit = idx["by_id"].get(ref[len(tr_catalog.LOG_PREFIX):])
        if hit is not None:
            return {**out, "hit": hit}
        r, m, _ = tr_catalog.resolve_with_candidates(conn, user_id, ref)
        if r is not None and (r["slug"].lower() == ref.lower() or (m or {}).get("app_exercise_id") == ref):
            row, meta = r, m   # any other answer took the ID for a name: the name the caller gave decides instead
    if row is None:
        hits, rows = _library_hits(idx, name)
        if len(hits) == 1:
            return {**out, "hit": hits[0]}
        if hits:   # several library entries carry this name: the caller picks one
            return {**out, "candidates": _library_candidates(idx, name, hits, rows)}
        row, meta, several = tr_catalog.resolve_with_candidates(conn, user_id, name)
        if row is None or several or not _names_catalog_row(row, meta, name):
            # nothing by that name, several catalog exercises share it, or only a loose match (a guess is not written)
            cands = list(dict.fromkeys([*list(several)[:5], *_library_candidates(idx, name, [], rows)[:5]]))
            cands += [c for c in _catalog_candidates(idx, name, 8) if c not in cands][:5]
            return {**out, "candidates": cands}
    out["catalog"] = row
    if meta and meta.get("status") == "banned":
        out["banned"] = f"{row['name_zh']} 是禁用动作" + (f"：{meta['reason']}" if meta.get("reason") else "")
    entries = _library_for_catalog_row(idx, row)
    if len(entries) > 1:   # several library entries are this catalog exercise: the linked one, else the one named like it
        linked = {(meta or {}).get("app_exercise_id")} - {None}
        refs = {prefix + row["slug"] for prefix in CATALOG_SOURCE_PREFIXES}
        for narrower in ([e for e in entries if e["id"] in linked], [e for e in entries if e.get("source_id") in refs],
                         [e for e in entries if _norm(e["name"]) == _norm(row["name_zh"])]):
            if len(narrower) == 1:
                entries = narrower
                break
    if len(entries) == 1:
        out["hit"] = entries[0]
    elif entries:
        out["catalog"] = None
        out["candidates"] = [e["name"] for e in entries][:8]
    return out


def search_exercises(conn, user_id: int, query: str | None = "", client=None,
                     muscle: str | None = None, equipment: str | None = None,
                     pattern: str | None = None, include_banned: bool = True,
                     limit: int = 30) -> list[dict]:
    """Search the bilingual exercise catalog (plus SparkyFitness library when linked) by name / alias / muscle / equipment / movement pattern."""
    from ..training import catalog as tr_catalog
    cat_hits = tr_catalog.search(
        conn, user_id=user_id, query=query, muscle=muscle,
        equipment=equipment, pattern=pattern, include_banned=include_banned, limit=limit,
    )
    sparky_by_norm: dict[str, dict] = {}
    sparky_lib: list[dict] = []
    idx: dict | None = None
    try:
        sp_client = client or sparky_client.reader_for_user(conn, user_id)
        idx = exercise_index(conn, user_id, sp_client)
        sparky_lib = idx["library"]
        for e in sparky_lib:
            sparky_by_norm[_norm(e["name"])] = e
            sparky_by_norm[_strip_paren(e["name"])] = e
    except Exception:
        pass

    out: list[dict] = []
    seen_app_ids: set[str] = set()
    for c in cat_hits:
        app_id = c.get("app_exercise_id")
        if not app_id and sparky_by_norm:
            sp = sparky_by_norm.get(_norm(c["name_zh"])) or sparky_by_norm.get(_strip_paren(c["name_zh"]))
            if sp:
                app_id = sp["id"]
        if app_id:
            seen_app_ids.add(app_id)
        out.append({
            "slug": c["slug"],
            "exercise_id": app_id or c["slug"],
            "name": c["name_zh"],
            "name_zh": c["name_zh"],
            "name_en": c["name_en"],
            "category": c["category"],
            "movement_pattern": c["movement_pattern"],
            "movement_pattern_zh": c.get("movement_pattern_zh"),
            "equipment": c["equipment"],
            "equipment_zh": c["equipment_zh"],
            "primary_muscles": c["primary_muscles"],
            "primary_muscles_zh": c["primary_muscles_zh"],
            "secondary_muscles": c["secondary_muscles"],
            "status": c["status"],
            "cues": c["cues"],
            "reason": c["reason"],
            "joint_flags": c["joint_flags"],
            "per_side": c["per_side"],
        })

    # Append any custom SparkyFitness exercises not in the catalog when no structured filter is active
    if idx and not (muscle or equipment or pattern):
        q = _norm(query)
        for e in sparky_lib:
            if e["id"] in seen_app_ids:
                continue
            m = idx["meta_by_app_id"].get(e["id"])
            names = [e["name"], *(_meta_names(m) if m else [])]
            if not q or any(q in _norm(x) for x in names):
                st = (m or {}).get("status") or ("banned" if banned_reason(idx, e["name"], e["id"]) else "active")
                if not include_banned and st == "banned":
                    continue
                out.append({
                    "slug": (m or {}).get("exercise_ref") or e["id"],
                    "exercise_id": e["id"],
                    "name": e["name"],
                    "name_zh": e["name"],
                    "name_en": (m or {}).get("name_en"),
                    "category": e.get("category"),
                    "movement_pattern": None,
                    "movement_pattern_zh": None,
                    "equipment": [],
                    "equipment_zh": [],
                    "primary_muscles": e.get("primary_muscles") or [],
                    "primary_muscles_zh": [],
                    "secondary_muscles": [],
                    "status": st,
                    "cues": (m or {}).get("cues"),
                    "reason": (m or {}).get("reason"),
                    "joint_flags": {},
                    "per_side": False,
                })
    return out[:limit]


# ---------------------------------------------------------------- workouts
def _check_set(ex: str, s: dict) -> None:
    if s.get("reps") is not None and not 0 <= s["reps"] <= 100:
        raise ValueError(f"{ex}：次数 {s['reps']} 不合理")
    if s.get("weight_kg") is not None and not 0 <= s["weight_kg"] <= 400:
        raise ValueError(f"{ex}：重量 {s['weight_kg']}kg 不合理（哑铃写单只、绳索写每侧）")
    if s.get("rir") is not None and not 0 <= s["rir"] <= 10:
        raise ValueError(f"{ex}：RIR 只能是 0–10")
    if s.get("duration_s") is not None and not 0 < s["duration_s"] <= 6 * 3600:
        raise ValueError(f"{ex}：时长 {s['duration_s']} 秒不合理")
    if all(s.get(k) is None for k in ("reps", "weight_kg", "duration_s")):
        raise ValueError(f"{ex}：每组至少要有次数、重量或时长之一")


def _session_exercise_ids(session: dict) -> set:
    if session.get("type") == "preset":
        return {e.get("exercise_id") for e in session.get("exercises") or []}
    return {session.get("exercise_id")}


def _banned_message(reasons: list[str]) -> str:
    return ("拒绝写入：" + "；".join(dict.fromkeys(reasons)) + "。这些动作在禁用名单里，整次训练都没有记录；"
            "请把禁用动作去掉（或换成替代动作，get_exercise_rules 看要点）再记。")


def _link_meta(conn, user_id: int, slug: str, exercise_id) -> None:
    """The user's exercise_meta row of this catalog exercise (when there is one without a library ID) now points at it."""
    conn.execute("UPDATE exercise_meta SET app_exercise_id = %s WHERE user_id = %s AND exercise_ref = %s AND app_exercise_id IS NULL",
                 (str(exercise_id), user_id, slug))


def log_workout(conn: psycopg.Connection, user_id: int, a: dict, client=None) -> dict:
    d = check_date(conn, user_id, a["date"])
    if not a["exercises"]:
        raise ValueError("exercises 不能为空")
    for ex in a["exercises"]:
        if not ex["sets"]:
            raise ValueError(f"{ex['exercise']}：至少要有一组")
        for s in ex["sets"]:
            _check_set(ex["exercise"], s)
    # First check bans by exercise_meta alone (works without SparkyFitness), then do the full check against the exercise library
    meta_only = {"library": [], "by_id": {}, "meta": records_store.list_exercises(conn, user_id), "meta_by_app_id": {}}
    meta_only["meta_by_app_id"] = {m["app_exercise_id"]: m for m in meta_only["meta"] if m.get("app_exercise_id")}
    pre = [r for ex in a["exercises"] if (r := banned_reason(meta_only, ex["exercise"], ex.get("exercise_id")))]
    if pre:
        raise PermissionError(_banned_message(pre))
    be = backend(conn, user_id, client)
    idx = exercise_index(conn, user_id, be)
    # Check all exercises (a banned one rejects the whole call), then write
    from ..training import catalog as tr_catalog
    banned, unknown, resolved = [], [], []
    with tr_catalog.lookup_scope():   # the catalog and the user's own exercises are read once for the whole workout
        for ex in a["exercises"]:
            if reason := banned_reason(idx, ex["exercise"], ex.get("exercise_id")):
                banned.append(reason)
                continue
            m = match_exercise(conn, user_id, idx, ex["exercise"], ex.get("exercise_id"))
            hit = m["hit"]
            if reason := m["banned"] or (hit and banned_reason(idx, hit["name"], hit["id"])):
                banned.append(reason)
                continue
            if hit is None and m["catalog"] is None and not a["create_missing_exercises"]:
                unknown.append({"exercise": ex["exercise"], "candidates": m["candidates"]})
            resolved.append((ex, hit, m["catalog"]))
    if banned:
        raise PermissionError(_banned_message(banned))
    if unknown:
        raise ValueError("这些动作在动作库里对不上：" + json.dumps(unknown, ensure_ascii=False)
                         + "。用候选里的名字或 exercise_id 再试；确实是新动作就让用户确认后用 create_missing_exercises=true")
    existing = be.workout_day(d)
    done_ids = set().union(*(_session_exercise_ids(s) for s in existing)) if existing else set()
    exercises, created_ex, added = [], [], {}
    for i, (ex, hit, row) in enumerate(resolved):
        if hit is None:
            # A catalog exercise (shared, or the user's own my_N) logged for the first time joins the library under its
            # catalog name; anything else is a new exercise the user confirmed, created under the name given. Once per
            # workout: the same exercise listed twice is one library entry.
            key = ("catalog", row["slug"]) if row else ("name", _norm(ex["exercise"]))
            if key not in added:
                added[key] = be.create_exercise(row["name_zh"] if row else ex["exercise"].strip(), catalog_row=row)
                if row:
                    _link_meta(conn, user_id, row["slug"], added[key]["id"])
                created_ex.append(added[key]["name"])
            hit = added[key]
        exercises.append({
            "exercise_id": hit["id"], "sort_order": i, "duration_minutes": 0, "notes": ex.get("notes"),
            "sets": [{k: v for k, v in {
                "set_number": n + 1, "set_type": s.get("set_type") or "Working Set", "reps": s.get("reps"),
                "weight": s.get("weight_kg"), "rir": s.get("rir"), "duration": s.get("duration_s"),
                "notes": s.get("notes")}.items() if v is not None} for n, s in enumerate(ex["sets"])]})
    dups = [ex["exercise"] for (ex, *_), e in zip(resolved, exercises) if e["exercise_id"] in done_ids]
    if dups and not a["allow_duplicate"]:
        return {"created": None, "skipped_duplicate": True, "reason":
                f"{d} 已经记过 {'、'.join(dups)}（可能在 SparkyFitness app 里记过了），当作重复没写；"
                "用 get_training_log 核对，确认是另一次训练再用 allow_duplicate=true"}
    body = {"entry_date": d.isoformat(), "name": a["name"].strip() or "训练", "notes": a.get("notes"),
            "source": SOURCE, "exercises": exercises}
    row = be.create_session({k: v for k, v in body.items() if v is not None})
    writelog.record(conn, "session", "create", row["id"], None, {"id": row["id"], "date": d.isoformat(), "type": "preset"})
    be.after_write(workouts=[d])
    return {"created": {"id": row["id"], "date": d.isoformat(), "name": row.get("name"),
                        "exercises": [{"name": (x.get("exercise_snapshot") or {}).get("name") or x.get("name"),
                                       "sets": len(x.get("sets") or [])} for x in row.get("exercises") or []]},
            "new_exercises_in_library": created_ex,
            "undo": "记错了可以用 undo_sparky_entry(kind=workout, date, id) 删掉"}


# ---------------------------------------------------------------- weight / body data
CHECKIN_FIELDS = {"weight_kg": "weight", "body_fat_pct": "body_fat_percentage", "waist_cm": "waist",
                  "muscle_mass_kg": "muscle_mass_kg", "body_water_pct": "body_water_percentage",
                  "bone_mass_kg": "bone_mass_kg", "bmr_kcal": "bmr"}
CHECKIN_RANGES = {"weight_kg": (30, 250), "body_fat_pct": (3, 60), "waist_cm": (50, 180), "muscle_mass_kg": (15, 120),
                  "body_water_pct": (30, 75), "bone_mass_kg": (1, 8), "bmr_kcal": (800, 4000)}


def log_weight(conn: psycopg.Connection, user_id: int, a: dict, client=None) -> dict:
    d = check_date(conn, user_id, a["date"])
    want = {}
    for k, col in CHECKIN_FIELDS.items():
        v = a.get(k)
        if v is None:
            continue
        lo, hi = CHECKIN_RANGES[k]
        if not lo <= v <= hi:
            raise ValueError(f"{k} = {v} 不在合理范围 {lo}–{hi}（体重用 kg）")
        want[col] = v
    if not want:
        raise ValueError("至少要有一个数值（weight_kg / body_fat_pct / waist_cm …）")
    be = backend(conn, user_id, client)
    cur = be.checkin(d)
    same = {c: v for c, v in want.items() if cur.get(c) is not None and abs(float(cur[c]) - v) < 1e-6}
    conflict = {c: {"existing": float(cur[c]), "new": v} for c, v in want.items()
                if cur.get(c) is not None and c not in same}
    if conflict and not a["overwrite"]:
        return {"written": None, "conflicts": conflict, "reason":
                f"{d} 已经有不同的数值，没覆盖；确认用新数值就用 overwrite=true（例如同一天称了两次，按早上空腹那次）"}
    todo = {c: v for c, v in want.items() if c not in same}
    if not todo:
        return {"written": None, "unchanged": same, "reason": f"{d} 已经记过同样的数值，没重复写"}
    be.save_checkin(d, todo)
    writelog.record(conn, "weight", "update" if cur else "create", d.isoformat(),
                    {"date": d.isoformat(), **{c: cur.get(c) for c in todo}} if cur else None,
                    {"date": d.isoformat(), **todo})
    be.after_write(weight=[d])
    return {"written": {"date": d.isoformat(), **todo}, "unchanged": same, "overwrote": conflict or None}


# ---------------------------------------------------------------- lookups
def _day_rows(be, kind: str, d: date) -> list[dict]:
    if kind == "food":
        return be.food_day(d)
    if kind in ("workout", "set"):
        return be.workout_day(d)
    raise ValueError("kind 只能是 food / workout / set / weight")


def _entry_path(kind: str, row: dict) -> str:
    if kind == "food":
        return f"/food-entries/{row['id']}"
    # The butler writes whole sessions (preset entries); a standalone exercise entry has its own path
    return f"/exercise-preset-entries/{row['id']}" if row.get("type", "preset") == "preset" else f"/exercise-entries/{row['id']}"


def _match_food(rows: list[dict], d: date, meal: str | None, food: str | None, hhmm: str | None) -> dict:
    """Exactly one food entry by meal + food name (+ time); 0 or several matches refuse with what was found."""
    if meal not in MEALS or not (food or "").strip():
        raise ValueError("没给 id 时要给 meal（breakfast / lunch / dinner / snacks）和 food 精确匹配；"
                         "或用 get_nutrition(include_entries=true) 查 id")
    if hhmm and not TIME_RE.match(hhmm):
        raise ValueError("time 要是 24 小时制 HH:MM")
    hits = [r for r in rows if r.get("meal_type") == meal and _norm(r.get("food_name")) == _norm(food)
            and (not hhmm or (r.get("entry_time") or "")[:5] == hhmm)]
    if not hits:
        raise ValueError(f"{d} {MEALS[meal]}没有「{food}」{f'（{hhmm}）' if hhmm else ''}；"
                         "用 get_nutrition(include_entries=true) 核对名字或拿 id")
    if len(hits) > 1:
        found = "；".join(f"id {r['id']}（{(r.get('entry_time') or '')[:5] or '无时间'}，{r.get('source') or '其他来源'}）"
                         for r in hits)
        raise ValueError(f"{d} {MEALS[meal]}「{food}」有 {len(hits)} 条，不确定删哪条：{found}。给 time 或 id 再试")
    return hits[0]


def _food_row(be, d: date, entry_id) -> dict:
    row = next((r for r in _day_rows(be, "food", d) if str(r.get("id")) == str(entry_id)), None)
    if row is None:
        raise ValueError(f"{d} 没有这条饮食记录：{entry_id}（用 get_nutrition(include_entries=true) 查 id 和日期）")
    return row


def _session_entries(s: dict) -> list[dict]:
    """Exercise entries of one SparkyFitness session: the exercises of a preset session, or the standalone entry itself."""
    return s.get("exercises") or [] if s.get("type", "preset") == "preset" else [s]


def _find_set(be, d: date, set_id) -> tuple[dict, dict, dict]:
    for s in _day_rows(be, "set", d):
        for e in _session_entries(s):
            for x in e.get("sets") or []:
                if str(x.get("id")) == str(set_id):
                    return s, e, x
    raise ValueError(f"{d} 没有这一组：{set_id}（组的 id 在 get_training_log 里）")


SET_KEYS = ("set_number", "set_type", "reps", "weight", "duration", "rest_time", "notes", "rpe", "rir", "is_pr", "distance")


def _clean_sets(sets: list[dict]) -> list[dict]:
    """Sets as SparkyFitness accepts them back (PUT replaces all sets of the exercise entry; ids are not sent)."""
    out = []
    for n, x in enumerate(sorted(sets, key=lambda x: x.get("set_number") or 0)):
        out.append({**{k: x.get(k) for k in SET_KEYS if x.get(k) is not None}, "set_number": n + 1})
    return out


# ---------------------------------------------------------------- edit
def update_food_entry(conn: psycopg.Connection, user_id: int, a: dict, client=None) -> dict:
    """Change one food entry of any source. Portion / meal / date / time: edited in place (same id).
    New name, amount or nutrition: written as a new entry with the full corrected values (old one removed), returns the new id."""
    d = date.fromisoformat(a["date"])
    if a.get("meal") and a["meal"] not in MEALS:
        raise ValueError(f"meal 只能是 {', '.join(MEALS)}")
    if a.get("time") and not TIME_RE.match(a["time"]):
        raise ValueError("time 要是 24 小时制 HH:MM")
    portion = a.get("portion")
    if portion is not None and not 0 < portion <= 20:
        raise ValueError("portion 是相对现在份量的倍数（0.5 = 一半），要 > 0")
    new_d = check_date(conn, user_id, a["new_date"]) if a.get("new_date") else d
    be = backend(conn, user_id, client)
    row = _food_row(be, d, a["id"])
    meal = a.get("meal") or row.get("meal_type")
    hhmm = a.get("time") or (row.get("entry_time") or "")[:5] or None
    nutrition = ("food", "amount", "calories", "protein_g", "carbs_g", "fat_g", "saturated_fat_g", *extras.OPTIONAL)
    renamed, warnings, item, carry = False, [], None, portion or 1   # item: the corrected values when written as a new entry
    if all(a.get(k) is None for k in nutrition):
        if portion is None and not a.get("meal") and not a.get("new_date") and not a.get("time"):
            raise ValueError("没有要改的字段")
        body = {"quantity": round((row.get("quantity") or 1) * (portion or 1), 4), "unit": row.get("unit"),
                "entry_date": new_d.isoformat(), "meal_type": meal,
                "entry_time": hhmm, "notes": row.get("notes"), "variant_id": row.get("variant_id")}
        new = be.update_food(row, {k: v for k, v in body.items() if v is not None})
    else:
        carry = 1   # the new values below already carry the scaling
        cur = sparky_client._food_entry(row)
        for k, v in (extras.load(conn, user_id, d, d).get(str(row["id"])) or {}).items():   # added sugar etc. live in the extras
            if k in extras.OPTIONAL and cur.get(k) is None and v is not None:
                cur[k] = float(v)
        # Saturated fat, sugar, added sugar, fibre, sodium not given follow the portion, or (no portion) the change in calories
        f = portion or 1
        if portion is None and a.get("calories") is not None and cur.get("calories"):
            f = a["calories"] / cur["calories"]
        scaled = lambda k: None if cur.get(k) is None else round(cur[k] * f, 1)
        renamed = bool(a.get("food")) and a["food"].strip() != (row.get("food_name") or "").strip()   # another food: sugar unknown
        item = {"date": new_d.isoformat(), "meal": meal, "time": hhmm, "notes": row.get("notes"),
                "food": a.get("food") or row.get("food_name"),
                "amount": a.get("amount") or (f"{cur['quantity'] * (portion or 1):g} {cur['unit'] or '份'}"),
                **{k: a[k] if a.get(k) is not None else (None if cur.get(k) is None else round(cur[k] * (portion or 1), 1))
                   for k in ("calories", "protein_g", "carbs_g", "fat_g")},   # macros: the portion only, so a calories-only change still fails the check
                **{k: a[k] if a.get(k) is not None else (None if renamed and k in extras.OPTIONAL else scaled(k))
                   for k in ("saturated_fat_g", *extras.OPTIONAL)},
                "alcohol_g": None if row.get("alcohol_g") is None else round(row["alcohol_g"] * (row.get("quantity") or 1)
                                                                             / (row.get("serving_size") or 1) * f, 1)}
        for k in ("calories", "protein_g", "carbs_g", "fat_g"):
            item[k] = item[k] or 0
        if item["saturated_fat_g"] is not None and (item["saturated_fat_g"] > item["fat_g"] + 0.5 or a.get("fat_g") is not None):
            item["saturated_fat_g"] = min(item["saturated_fat_g"], item["fat_g"])
        warnings = _check_food(item)
        new = be.create_food(new_d, item)
        be.delete_food(row)
    writelog.record(conn, "food", "update", row["id"], row, new)
    _pantry_follow(conn, user_id, row["id"], new["id"])   # replaced entry: undo / delete of the new one restores the pantry
    if renamed:
        conn.execute("DELETE FROM food_entry_extras WHERE user_id = %s AND entry_id = %s", (user_id, str(row["id"])))
    else:   # added sugar etc. follow the entry (scaled by the portion)
        extras.carry_over(conn, user_id, row["id"], new["id"], new_d, carry)
    if item is not None:   # the corrected values (given, or scaled) are the entry's extras; added sugar has no SparkyFitness field
        extras.set_values(conn, user_id, new["id"], new_d, {k: item.get(k) for k in extras.OPTIONAL})
    be.after_write(food=[d, new_d])
    out = sparky_client._food_entry({**new, "entry_date": str(new.get("entry_date") or new_d)})
    return {"updated": {k: v for k, v in out.items() if v is not None}, "previous_id": row["id"],
            "note": None if str(new["id"]) == str(row["id"]) else "改了名称 / 营养：换成了一条新记录（新 id），原来那条已删",
            **({"warnings": warnings} if warnings else {})}


def update_set(conn: psycopg.Connection, user_id: int, day: str, set_id, reps, weight_kg, rir, client=None) -> dict:
    """Change reps / weight / RIR of one set (any source). Only the given fields change."""
    d = date.fromisoformat(day)
    if reps is None and weight_kg is None and rir is None:
        raise ValueError("reps、weight_kg、rir 至少给一个")
    be = backend(conn, user_id, client)
    s, e, x = _find_set(be, d, set_id)
    before = _clean_sets(e.get("sets") or [])
    after = []
    for y in sorted(e.get("sets") or [], key=lambda y: y.get("set_number") or 0):
        if str(y.get("id")) == str(set_id):
            y = {**y, **{k: v for k, v in (("reps", reps), ("weight", weight_kg), ("rir", rir)) if v is not None}}
            _check_set(e.get("name") or "这一组", {"reps": y.get("reps"), "weight_kg": y.get("weight"), "rir": y.get("rir"),
                                                  "duration_s": y.get("duration")})
        after.append(y)
    after = _clean_sets(after)
    be.replace_sets(e["id"], after)
    writelog.record(conn, "sets", "update", e["id"], {"date": d.isoformat(), "entry_id": e["id"], "sets": before},
                    {"date": d.isoformat(), "entry_id": e["id"], "sets": after})
    be.after_write(workouts=[d])
    n = next(i for i, y in enumerate(sorted(e.get("sets") or [], key=lambda y: y.get("set_number") or 0))
             if str(y.get("id")) == str(set_id))
    name = (e.get("exercise_snapshot") or {}).get("name") or e.get("name")
    return {"updated": {"date": d.isoformat(), "exercise": name, "set": n + 1, "was": before[n], "now": after[n]},
            "note": "这个动作的各组 id 已经换新，再改要重新 get_training_log"}


# ---------------------------------------------------------------- delete (any source; the tools ask the user first)
def undo_entry(conn: psycopg.Connection, user_id: int, kind: str, day: str, entry_id: str | None = None, client=None,
               *, meal: str | None = None, food: str | None = None, time: str | None = None) -> dict:
    """Delete one record of any source (written by the AI, logged in the app, migrated): a food entry (id, or date + meal + name
    (+ time)), a whole workout session (id), one set (set id) or that day's weight / body check-in. Logged with the full
    old values, so rollback_write can put it back."""
    d = date.fromisoformat(day)
    if kind not in ("food", "workout", "set", "weight"):
        raise ValueError("kind 只能是 food / workout / set / weight")
    if not entry_id and kind in ("workout", "set"):
        raise ValueError("训练 / 组要给 id（get_training_log 里有）")
    be = backend(conn, user_id, client)
    res = _undo(conn, user_id, be, kind, d, entry_id, meal, food, time)
    target = {"food": "food", "weight": "weight"}.get(kind, "workouts")   # workout / set -> that day's workouts
    be.after_write(**{target: [d]})
    return res


def _undo(conn, user_id: int, be, kind: str, d: date, entry_id, meal, food, time) -> dict:
    if kind == "weight":
        res = _delete_weight(conn, be, d)
        weight_store.delete(conn, user_id, d)   # its measuring conditions go with it
        return res
    if kind == "set":
        return _delete_set(conn, be, d, entry_id)
    rows = _day_rows(be, kind, d)
    if entry_id:
        row = next((r for r in rows if str(r.get("id")) == str(entry_id)), None)
        if row is None:
            raise ValueError(f"{d} 没有这条记录：{entry_id}")
    else:
        row = _match_food(rows, d, meal, food, time)
    if kind == "food":
        be.delete_food(row)
    else:
        be.delete_session(row)
    writelog.record(conn, "food" if kind == "food" else "session", "delete", row["id"], row, None)
    back = _pantry_back(conn, user_id, row["id"]) if kind == "food" else {}
    return {"deleted": {"kind": kind, "date": d.isoformat(), "id": row["id"],
                        "name": row.get("food_name") or row.get("name"), "source": row.get("source")},
            **({"pantry_restored": back["restored"]} if back.get("restored") else {}),
            **({"pantry_not_restored": back["not_restored"]} if back.get("not_restored") else {})}


def _pantry_back(conn, user_id: int, entry_id) -> dict:
    """A food entry is gone: what it took from the pantry goes back (grocery/pantry_auto.py, issue #104)."""
    from ..grocery import pantry_auto
    return pantry_auto.restore(conn, user_id, entry_id)


def _pantry_follow(conn, user_id: int, old_id, new_id) -> None:
    """A food entry was replaced by a new id: its pantry deductions move with it."""
    if str(old_id) != str(new_id):
        from ..grocery import pantry_auto
        pantry_auto.rekey(conn, user_id, old_id, new_id)


def _delete_set(conn, be, d: date, set_id) -> dict:
    s, e, x = _find_set(be, d, set_id)
    sets = e.get("sets") or []
    if len(sets) == 1:
        raise ValueError("这是这个动作唯一的一组；删整次训练用 kind=workout")
    before = _clean_sets(sets)
    after = _clean_sets([y for y in sets if str(y.get("id")) != str(set_id)])
    be.replace_sets(e["id"], after)
    writelog.record(conn, "sets", "update", e["id"], {"date": d.isoformat(), "entry_id": e["id"], "sets": before},
                    {"date": d.isoformat(), "entry_id": e["id"], "sets": after})
    name = (e.get("exercise_snapshot") or {}).get("name") or e.get("name")
    return {"deleted": {"kind": "set", "date": d.isoformat(), "exercise": name,
                        "set": {k: x.get(k) for k in ("set_number", "reps", "weight", "rir") if x.get(k) is not None}}}


CHECKIN_COLUMNS = ("weight", "neck", "waist", "hips", "steps", "height", "body_fat_percentage", "muscle_mass_kg",
                   "bone_mass_kg", "body_water_percentage", "bmr")


def _delete_weight(conn, be, d: date) -> dict:
    cur = be.checkin(d)
    if not cur.get("id"):
        raise ValueError(f"{d} 没有称重 / 体成分记录")
    before = {"date": d.isoformat(), **{c: cur[c] for c in CHECKIN_COLUMNS if cur.get(c) is not None}}
    be.delete_checkin(cur)
    writelog.record(conn, "weight", "delete", d.isoformat(), before, None)
    return {"deleted": before}


def delete_food_entry(conn: psycopg.Connection, user_id: int, day: date, entry_id: str, client=None) -> dict:
    """The user deletes one of their own food entries from the Today page (any source: logged by the AI, in the app, migrated).
    Uses the user's own read-write key, so only that user's SparkyFitness data can be touched; the entry must be on that day."""
    be = backend(conn, user_id, client)
    row = next((r for r in _day_rows(be, "food", day) if str(r.get("id")) == str(entry_id)), None)
    if row is None:
        raise LookupError(f"{day} 没有这条饮食记录（可能已经删了）")
    be.delete_food(row)
    _pantry_back(conn, user_id, row["id"])
    be.after_write(food=[day])
    return {"deleted": {"id": row["id"], "date": day.isoformat(), "meal": row.get("meal_type"),
                        "food": row.get("food_name"), "source": row.get("source")}}


# ---------------------------------------------------------------- rollback (assistant/writelog.py)
def _recreate_food(client, row: dict) -> dict:
    meal_ids = {m["name"]: m["id"] for m in client.get("/meal-types")}
    body = {"food_id": row.get("food_id"), "variant_id": row.get("variant_id"), "quantity": row.get("quantity") or 1,
            "unit": row.get("unit"), "entry_date": str(row["entry_date"])[:10],
            "entry_time": (row.get("entry_time") or "")[:5] or None, "meal_type": row.get("meal_type"),
            "meal_type_id": meal_ids.get(row.get("meal_type")), "notes": row.get("notes"),
            "source": row.get("source"), "source_id": row.get("source_id")}
    return client.request("POST", "/food-entries", {k: v for k, v in body.items() if v is not None})


def _recreate_session(client, s: dict) -> dict:
    def ex_body(e, i):
        return {"exercise_id": e.get("exercise_id"), "sort_order": i, "duration_minutes": e.get("duration_minutes") or 0,
                "notes": e.get("notes"), "sets": _clean_sets(e.get("sets") or [])}
    d = str(s["entry_date"])[:10]
    if s.get("type", "preset") == "preset":
        body = {"entry_date": d, "name": s.get("name") or "训练", "notes": s.get("notes"), "source": s.get("source"),
                "exercises": [{k: v for k, v in ex_body(e, i).items() if v is not None}
                              for i, e in enumerate(s.get("exercises") or [])]}
        return client.request("POST", "/exercise-preset-entries", {k: v for k, v in body.items() if v is not None})
    body = {**ex_body(s, 0), "entry_date": d, "calories_burned": s.get("calories_burned") or 0}
    body.pop("sort_order")
    return client.request("POST", "/exercise-entries", {k: v for k, v in body.items() if v is not None})


def _rollback_dates(kind: str, before, after) -> dict:
    """The dates a rollback of this log row touches, for the dual write (mirror.after_write keywords)."""
    rows = [r for r in (before, after) if isinstance(r, dict)]
    if kind == "food":
        return {"food": [r.get("entry_date") for r in rows]}
    if kind in ("session", "sets"):
        return {"workouts": [r.get("date") or r.get("entry_date") for r in rows]}
    if kind == "weight":
        return {"weight": [r.get("date") for r in rows]}
    return {}


def rollback(conn, user_id: int, kind: str, action: str, before, after, client=None) -> dict:
    """Put a logged change back, on the user's current store (ids are the same on both, so rows logged before the switch
    to own only roll back there too)."""
    be = backend(conn, user_id, client)
    res = _rollback(conn, user_id, be, kind, action, before, after)
    be.after_write(**_rollback_dates(kind, before, after))
    return res


def _rollback(conn, user_id: int, be, kind: str, action: str, before, after) -> dict:
    if kind == "food":
        if action == "create":
            row = _food_row(be, date.fromisoformat(str(after["entry_date"])[:10]), after["id"])
            be.delete_food(row)
            _pantry_back(conn, user_id, row["id"])
            return {"deleted": row["id"]}
        if action == "delete":
            return {"restored": be.recreate_food(before)["id"]}
        # update: in place -> put the old portion / meal / date / time back; replaced -> remove the new one, restore the old one
        new = _food_row(be, date.fromisoformat(str(after["entry_date"])[:10]), after["id"])
        if str(after["id"]) == str(before["id"]):
            body = {"quantity": before.get("quantity"), "unit": before.get("unit"),
                    "entry_date": str(before["entry_date"])[:10], "meal_type": before.get("meal_type"),
                    "entry_time": (before.get("entry_time") or "")[:5] or None, "notes": before.get("notes"),
                    "variant_id": before.get("variant_id")}
            be.update_food(new, {k: v for k, v in body.items() if v is not None}, meal_id=False)
            return {"restored": new["id"]}
        be.delete_food(new)
        old = be.recreate_food(before)
        _pantry_follow(conn, user_id, new["id"], old["id"])
        return {"restored": old["id"], "deleted": new["id"]}
    if kind == "session":
        if action == "create":
            d = date.fromisoformat(after["date"])
            row = next((r for r in _day_rows(be, "workout", d) if str(r.get("id")) == str(after["id"])), None)
            if row is None:
                raise ValueError("这次训练已经不在了")
            be.delete_session(row)
            return {"deleted": row["id"]}
        return {"restored": be.recreate_session(before)["id"]}
    if kind == "sets":
        d = date.fromisoformat(before["date"])
        rows = _day_rows(be, "set", d)
        entry = next((e for s in rows for e in _session_entries(s) if str(e.get("id")) == str(after.get("entry_id")
                                                                                              or before.get("entry_id"))), None)
        if entry is None:
            raise ValueError("这个动作已经不在了")
        be.replace_sets(entry["id"], before["sets"])
        return {"restored_sets": len(before["sets"])}
    if kind == "weight":
        d = (before or after)["date"]
        if before is None:  # the AI created that day's check-in: remove it
            cur = be.checkin(date.fromisoformat(d))
            if cur.get("id"):
                be.delete_checkin(cur)
            return {"deleted": d}
        vals = {c: before.get(c) for c in (before if action == "delete" else after) if c != "date"}
        be.save_checkin(date.fromisoformat(d), vals)
        return {"restored": {"date": d, **vals}}
    raise ValueError(f"不支持回滚 {kind}")


# ---------------------------------------------------------------- store back ends (issue #252)
class SparkyBackend:
    """The records on SparkyFitness through the user's read-write key: exactly the requests made before the split."""
    own = False

    def __init__(self, conn, user_id: int, client):
        self.conn, self.user_id, self.client = conn, user_id, client
        self._meal_ids: dict | None = None

    def after_write(self, **dates) -> None:
        mirror.after_write(self.conn, self.user_id, self.client, **dates)

    def meal_ids(self) -> dict:
        if self._meal_ids is None:
            self._meal_ids = {m["name"]: m["id"] for m in self.client.get("/meal-types")}
        return self._meal_ids

    # food
    def prepare_food(self) -> None:
        self.meal_ids()

    def food_day(self, d: date) -> list[dict]:
        return self.client.get(f"/food-entries/by-date/{d.isoformat()}") or []

    def create_food(self, d: date, it: dict) -> dict:
        return _create_food(self.client, self.meal_ids(), d, it)

    def delete_food(self, row: dict) -> None:
        self.client.request("DELETE", _entry_path("food", row))

    def update_food(self, row: dict, body: dict, meal_id: bool = True) -> dict:
        """In place (PUT, same id); body: quantity / unit / entry_date / meal_type / entry_time / notes / variant_id."""
        if meal_id and "meal_type" in body:   # the rollback path never sent it
            body = {**body, "meal_type_id": self.meal_ids().get(body["meal_type"])}
        body = {k: v for k, v in body.items() if v is not None}
        new = self.client.request("PUT", f"/food-entries/{row['id']}", body)
        return {**row, **(new or {}), **body}

    def recreate_food(self, before: dict) -> dict:
        return _recreate_food(self.client, before)

    # exercise library
    def library(self) -> list[dict]:
        return sparky_client.exercises(self.client)

    def create_exercise(self, name: str, catalog_row: dict | None = None) -> dict:
        """A new library exercise: a catalog exercise logged for the first time (its muscles, equipment and source_id
        w2w:<slug>, like the ones a saved plan creates), or a name the user confirmed as new."""
        body = {"name": name, "category": "strength", "source": "custom", "is_custom": True,
                "modality": "weight_reps", "description": "身体管家记录训练时新建（用户确认过）"}
        if catalog_row:
            body.update({k: v for k, v in {
                "category": catalog_row.get("category"), "modality": catalog_row.get("modality"),
                "source_id": CATALOG_SOURCE_PREFIXES[0] + catalog_row["slug"], "description": CATALOG_EXERCISE_NOTE,
                "equipment": catalog_row.get("equipment") or None,
                "primary_muscles": catalog_row.get("primary_muscles") or None,
                "secondary_muscles": catalog_row.get("secondary_muscles") or None}.items() if v is not None})
        new = self.client.request("POST", "/exercises", body, multipart_field="exerciseData")
        return {**new, "name": new.get("name") or name}

    # workouts
    def workout_day(self, d: date) -> list[dict]:
        return self.client.get("/v2/exercise-entries/by-date", selectedDate=d.isoformat()) or []

    def create_session(self, body: dict) -> dict:
        return self.client.request("POST", "/exercise-preset-entries", body)

    def recreate_session(self, before: dict) -> dict:
        return _recreate_session(self.client, before)

    def delete_session(self, row: dict) -> None:
        self.client.request("DELETE", _entry_path("workout", row))

    def delete_session_id(self, session_id) -> None:
        self.client.request("DELETE", f"/exercise-preset-entries/{session_id}")

    def replace_sets(self, entry_id, sets: list[dict]) -> None:
        self.client.request("PUT", f"/exercise-entries/{entry_id}", {"sets": sets})

    # weight / body data
    def checkin(self, d: date) -> dict:
        cur = self.client.get(f"/measurements/check-in/{d.isoformat()}") or {}
        if str(cur.get("entry_date") or d.isoformat())[:10] != d.isoformat():
            cur = {}  # SparkyFitness returns the latest check-in on or before the date, not only that day's
        return cur

    def save_checkin(self, d: date, vals: dict) -> None:
        self.client.request("POST", "/measurements/check-in", {"entry_date": d.isoformat(), **vals})

    def delete_checkin(self, cur: dict) -> None:
        self.client.request("DELETE", f"/measurements/check-in/{cur['id']}")


def backend(conn, user_id: int, client=None):
    """Where this user's records are written: a given client (tests, callers already holding one) -> SparkyFitness, or that
    back end itself; own only (flag own_food_only, ownstore/source.only) -> the own tables; else the SparkyFitness
    read-write key as before (raises SparkyError when the user has none)."""
    if client is not None:
        return client if hasattr(client, "food_day") else SparkyBackend(conn, user_id, client)
    from ..ownstore import source
    if source.only(conn, user_id):
        from ..ownstore.write import OwnBackend
        return OwnBackend(conn, user_id)
    return SparkyBackend(conn, user_id, sparky_client.write_client_for_user(conn, user_id))


def register_rollbacks(reg) -> None:
    """dl_app.py: the write-log kinds this module writes, and how to put them back."""
    def _rollback_row(conn, user_id, row, client=None):
        return rollback(conn, user_id, row["kind"], row["action"], row["before"], row["after"], client=client)
    for kind in ("food", "session", "sets", "weight"):
        reg.rollback(kind, _rollback_row)
