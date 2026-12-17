#!/usr/bin/env python3
"""Build site/index.html from data/cache/github.json, data/notes.yml and data/tasks.yml.

Run scripts/sync.py first. Never edit site/ by hand: it is rebuilt every time.
"""

import datetime as dt
import html
import json
import re
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
CSS = (ROOT / "assets" / "hub.css").read_text()
JS = (ROOT / "assets" / "hub.js").read_text()

# PR states, in the order they are worth looking at.
STATES = [
    ("merge", "Lista para mergear"),
    ("fail", "CI falla"),
    ("changes", "Cambios pedidos"),
    ("comments", "Comentarios por revisar"),
    ("approved", "Aprobada, CI en curso"),
    ("review", "En revisión"),
    ("rebase", "Necesita rebase"),
    ("draft", "Draft"),
]
STATE_LABEL = dict(STATES)
STATE_ORDER = {k: i for i, (k, _) in enumerate(STATES)}
WAITING = {"me": "Yo", "review": "Revisión", "design": "Diseño", "ci": "CI", "author": "Autor", "other": "Otros"}
REVIEW_TURN = {"first": "Por revisar", "me": "Te toca revisar de nuevo", "author": "Esperando al autor"}

e = html.escape


def load_yaml(name, default):
    path = ROOT / "data" / name
    return (yaml.safe_load(path.read_text()) if path.exists() else None) or default


def pr_state(p):
    if p["draft"]:
        return "draft"
    if p.get("open_threads") or p.get("new_comments"):
        return "comments"
    if p["conflict"]:
        return "rebase"
    if p["ci"] == "fail":
        return "fail"
    if p["changes_requested"]:
        return "changes"
    if p["approved_by"] and p["ci"] == "ok":
        return "merge"
    if p["approved_by"]:
        return "approved"
    return "review"


def strip_emoji(title):
    return re.sub(r"^:[a-z_]+:\s*", "", title)


def link_ref(ref, repo):
    """'#123' → link to penpot/penpot; a URL → link with a short label."""
    ref = str(ref)
    if ref.startswith("#"):
        return f'<a href="https://github.com/{repo}/issues/{ref[1:]}">{e(ref)}</a>'
    m = re.search(r"github\.com/([^/]+)/([^/]+)/(pull|issues)/(\d+)", ref)
    if m:
        # Issues of another repo (an idea of the hub) carry the repo name.
        label = f"#{m[4]}" if f"{m[1]}/{m[2]}" == repo else f"{m[2]}#{m[4]}"
    else:
        label = ref
    return f'<a href="{e(ref)}">{e(label)}</a>'


def pill(state):
    return f'<span class="pill st-{state}"><i></i>{e(STATE_LABEL[state])}</span>'


def wait_tag(key):
    return f'<span class="tag w-{e(key)}">{e(WAITING.get(key, key))}</span>' if key else ""


def ci_tag(ci):
    label = {"ok": "CI ok", "fail": "CI falla", "running": "CI en curso", "none": "sin CI"}[ci]
    return f'<span class="ci ci-{ci}">{label}</span>'


def pr_row(p, repo):
    note = p["note"] or {}
    who = ", ".join(p["approved_by"]) or ", ".join(p["assignees"]) or "—"
    search = " ".join([str(p["number"]), p["title"], note.get("next", ""), who]).lower()
    return f"""
<tr data-state="{p['state']}" data-search="{e(search)}">
  <td class="num"><a href="{e(p['url'])}">#{p['number']}</a></td>
  <td class="title">{e(strip_emoji(p['title']))}</td>
  <td>{pill(p['state'])}</td>
  <td class="next">{feedback_tag(p)} {e(note.get('next', '—'))} {wait_tag(note.get('waiting'))}</td>
  <td>{ci_tag(p['ci'])}</td>
  <td class="narrow">{e(p['base'])}</td>
  <td class="narrow">{e(who)}</td>
</tr>"""


def pr_table(prs, repo, table_id):
    rows = "".join(pr_row(p, repo) for p in prs)
    return f"""
<div class="tablebox"><table id="{table_id}">
  <thead><tr><th>PR</th><th>Título</th><th>Estado</th><th>Siguiente paso</th><th>CI</th>
  <th class="narrow">Base</th><th class="narrow">Aprobada / asignada</th></tr></thead>
  <tbody>{rows}</tbody>
</table></div>"""


BOARD = [("ideas", "Ideas"), ("todo", "Por empezar"), ("doing", "En curso"), ("waiting", "Esperando"),
         ("ds-drafts", "Drafts DS"), ("review", "En revisión"), ("done", "Listo")]
# Provisional: DS migration drafts wait here for the next ready batch.
DS_DRAFT_LABELS = {"WG adoption", "no issue required"}
DONE_DAYS = 7
IDEAS_HINT = '<p class="muted col-hint">Issues abiertas del repo del hub: cosas que no queremos olvidar.</p>'


def pr_column(p):
    """Board column of an open PR, from its state and its note."""
    waiting = (p["note"] or {}).get("waiting")
    if p["state"] == "draft" and DS_DRAFT_LABELS <= set(p["labels"]):
        return "ds-drafts"
    if p["state"] in ("merge", "fail", "changes", "comments") or waiting == "me":
        return "doing"
    if waiting in ("design", "other"):
        return "waiting"
    if p["state"] == "draft":
        return "doing"
    return "review"


def task_column(t):
    return {"todo": "todo", "doing": "doing", "waiting": "waiting", "done": "done"}.get(t.get("status"), "todo")


NOTE_COLUMNS = {"todo", "doing", "waiting", "review", "done", "hidden"}


def note_column(note, default="todo"):
    """Column of an issue or a PR to review: the note's status, or the default."""
    status = (note or {}).get("status", default)
    return status if status in NOTE_COLUMNS else default


def recent(date, days=DONE_DAYS):
    if not date:
        return True
    date = date if isinstance(date, dt.date) else dt.date.fromisoformat(str(date)[:10])
    return (dt.date.today() - date).days <= days


def feedback_tag(p):
    n = p.get("open_threads") or 0
    if n:
        return f'<span class="tag fb">{n} {"hilo" if n == 1 else "hilos"} sin resolver</span>'
    return '<span class="tag fb">Comentarios nuevos</span>' if p.get("new_comments") else ""


def closes_tag(p, repo):
    """Issues the PR closes: their own cards are hidden from the board."""
    refs = ", ".join(link_ref(f"#{n}", repo) for n in p.get("closes") or [])
    return f'<span class="tag">Cierra {refs}</span>' if refs else ""


def pr_card(p, repo):
    note = p["note"] or {}
    meta = " ".join(x for x in (closes_tag(p, repo), feedback_tag(p), wait_tag(note.get("waiting")),
                                ci_tag(p["ci"]) if p["ci"] != "none" else "") if x)
    return f"""
<li class="bcard k-pr">
  <div class="bcard-head"><span class="kind">PR</span> <a class="ref" href="{e(p['url'])}">#{p['number']}</a> {pill(p['state'])}</div>
  <div class="bcard-title">{e(strip_emoji(p['title']))}</div>
  {f'<p class="muted">{e(note["next"])}</p>' if note.get("next") else ""}
  {f'<div class="bcard-meta">{meta}</div>' if meta else ""}
</li>"""


def merged_card(p, repo):
    return f"""
<li class="bcard k-merged">
  <div class="bcard-head"><span class="kind">Mergeada</span> <a class="ref" href="{e(p['url'])}">#{p['number']}</a></div>
  <div class="bcard-title">{e(strip_emoji(p['title']))}</div>
  <div class="bcard-meta">{closes_tag(p, repo)} <span class="muted" data-date="{e(p['mergedAt'])}"></span></div>
</li>"""


def idea_card(i):
    body = " ".join((i["body"] or "").split())
    body = body[:160] + "…" if len(body) > 160 else body
    return f"""
<li class="bcard k-idea">
  <div class="bcard-head"><span class="kind">Idea</span> <a class="ref" href="{e(i['url'])}">#{i['number']}</a></div>
  <div class="bcard-title">{e(i['title'])}</div>
  {f'<p class="muted">{e(body)}</p>' if body else ""}
  <div class="bcard-meta"><span class="muted" data-date="{e(i['created'])}"></span>
    <span class="hint" title="Crea la tarea en data/tasks.yml y cierra la issue">Para pasarla a tarea: <code>scripts/promote.py {i['number']}</code></span></div>
</li>"""


def issue_card(i, note):
    note = note or {}
    meta = " ".join(f'<span class="tag">{e(l)}</span>' for l in i["labels"] if l != "needs triage")
    if i.get("milestone"):
        meta += f' <span class="tag">{e(i["milestone"])}</span>'
    return f"""
<li class="bcard k-issue">
  <div class="bcard-head"><span class="kind">Issue</span> <a class="ref" href="{e(i['url'])}">#{i['number']}</a> {wait_tag(note.get("waiting"))}</div>
  <div class="bcard-title">{e(i['title'])}</div>
  {f'<p class="muted">{e(note["next"])}</p>' if note.get("next") else ""}
  {f'<div class="bcard-meta">{meta}</div>' if meta else ""}
</li>"""


def review_card(r, note):
    note = note or {}
    state = "Draft" if r["draft"] else ("Con conflictos" if r["conflict"] else "Abierta")
    why = "Te piden revisión" if r["requested"] else "Asignada a ti"
    turn = r.get("turn", "first")
    return f"""
<li class="bcard k-review">
  <div class="bcard-head"><span class="kind">Revisar</span> <a class="ref" href="{e(r['url'])}">#{r['number']}</a> <span class="muted">de {e(r['author'] or '?')}</span> {wait_tag("author") if turn == "author" else ""}</div>
  <div class="bcard-title">{e(strip_emoji(r['title']))}</div>
  {f'<p class="muted">{e(note["next"])}</p>' if note.get("next") else ""}
  <div class="bcard-meta"><span class="tag turn-{turn}">{REVIEW_TURN[turn]}</span> <span class="tag">{why}</span> <span class="tag">{state}</span> {ci_tag(r['ci']) if r['ci'] != 'none' else ''}</div>
</li>"""


def task_card(t, repo):
    links = " ".join(link_ref(l, repo) for l in t.get("links") or [])
    items = "".join(f"<li>{e(i)}</li>" for i in t.get("items") or [])
    waiting = wait_tag(t.get("waiting")) if t.get("status") == "waiting" else ""
    return f"""
<li class="bcard k-task">
  <div class="bcard-head"><span class="kind">Tarea</span> {waiting}</div>
  <div class="bcard-title">{e(t['title'])}</div>
  {f'<p class="muted">{e(t["note"])}</p>' if t.get("note") else ""}
  {f'<ul class="task-items">{items}</ul>' if items else ""}
  <div class="bcard-meta">{links}</div>
</li>"""


MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def load_json(name, default):
    path = ROOT / "data" / name
    return json.loads(path.read_text()) if path.exists() else default


def reviewed_table(prs):
    """Other people's PRs I reviewed, per month of my first review."""
    if not prs:
        return ""
    months = {}
    for p in prs:
        months.setdefault(p["first_review"][:7], []).append(p)

    def row(label, items):
        n = lambda outcome: sum(1 for p in items if p.get("outcome") == outcome)
        merged = sum(1 for p in items if p["merged_by_me"])
        return (f'<tr><th scope="row">{label}</th><td>{len(items)}</td><td>{n("approved")}</td>'
                f'<td>{n("rejected")}</td><td>{n("pending")}</td><td>{merged}</td></tr>')

    rows = "".join(row(f'{MONTHS[int(m[5:]) - 1].capitalize()} {m[:4]}', items)
                   for m, items in sorted(months.items(), reverse=True))
    return f"""<section class="card"><h2>PRs de otras personas que he revisado</h2>
<div class="tablebox"><table class="reviewed">
  <thead><tr><th>Mes</th><th>Revisadas</th><th>Aprobadas</th><th>Rechazadas</th><th>En revisión</th><th>Mergeadas por mí</th></tr></thead>
  <tbody>{rows}</tbody>
  <tfoot>{row("Total", prs)}</tfoot>
</table></div>
<p class="muted">Cada PR cuenta en el mes de mi primera revisión, según mi última decisión: aprobada (aunque antes pidiera cambios), rechazada (pedí cambios y se cerró o mergeó sin mi aprobación) o en revisión (sigue abierta esperando al autor). Las que solo comenté y ya están cerradas no entran en esas tres columnas. Se actualiza al lanzar <code>scripts/sync.py</code> en local.</p></section>"""


def log_view(prs, tasks, repo):
    """The "Registro" tab: merged PRs and finished tasks, one card per month."""
    entries = [(p["mergedAt"][:10], "merged",
                f'<a href="{e(p["url"])}">#{p["number"]}</a> {e(strip_emoji(p["title"]))}'
                + (f' <span class="muted">· {e(p["milestone"])}</span>' if p.get("milestone") else ""))
               for p in prs]
    entries += [(str(t["done"]), "task",
                 e(t["title"]) + (" " + " ".join(link_ref(l, repo) for l in t.get("links") or [])
                                  if t.get("links") else ""))
                for t in tasks if t.get("done")]
    entries.sort(key=lambda x: x[0], reverse=True)
    months = {}
    for entry in entries:
        months.setdefault(entry[0][:7], []).append(entry)
    cards = []
    # Only the latest month starts open; <details> needs no script.
    for i, (month, items) in enumerate(months.items()):
        year, num = month.split("-")
        n_prs = sum(1 for _, kind, _ in items if kind == "merged")
        n_tasks = len(items) - n_prs
        rows = "".join(
            f'<li class="log-{kind}"><span class="log-date">{date[8:10]}/{date[5:7]}</span>'
            f'<span class="kind">{"PR" if kind == "merged" else "Tarea"}</span>'
            f'<span class="log-text">{text}</span></li>'
            for date, kind, text in items)
        cards.append(
            f'<details class="card log-month"{" open" if i == 0 else ""}><summary><h2>'
            f'{MONTHS[int(num) - 1].capitalize()} {year} '
            f'<span class="muted">· {n_prs} PRs mergeadas, {n_tasks} tareas</span></h2></summary>'
            f'<ul class="log">{rows}</ul></details>')
    total = sum(1 for e_ in entries if e_[1] == "merged")
    return total, "".join(cards) or '<section class="card"><p class="muted">—</p></section>'


CLOSE_DAYS = 30
VERDICT = {"APPROVED": "Aprobada", "CHANGES_REQUESTED": "Cambios pedidos",
           "COMMENTED": "Comentada", None: "Sin revisar"}


def days_since(iso, now):
    if not iso:
        return None
    return (now - dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))).days


def review_status(r, now):
    """What a PR the user reviews needs: (sort key, status label, css, days)."""
    turn = r.get("turn", "first")
    # While the author owes changes, the CI of their old push does not matter:
    # their next push is the one to approve.
    if r.get("ci_approval") and turn != "author":
        return (0, "CI esperando tu aprobación", "rv-warn", days_since(r.get("updated"), now))
    if r.get("verdict") == "APPROVED":
        if turn == "me":
            return (2, "Novedades tras aprobar", "rv-me", days_since(r.get("last_author"), now))
        return (4, "Aprobada, falta mergear", "rv-wait", days_since(r.get("last_mine"), now))
    if turn == "author":
        days = days_since(r.get("last_mine"), now)
        stale = (r.get("verdict") == "CHANGES_REQUESTED"
                 and (days_since(r.get("changes_at"), now) or 0) >= CLOSE_DAYS)
        if stale:
            return (0, f"Sin respuesta en más de {CLOSE_DAYS} días: cerrar", "rv-close", days)
        if r.get("verdict") == "CHANGES_REQUESTED" and days >= CLOSE_DAYS - 7:
            return (2, "Sin respuesta, cerca del mes", "rv-warn", days)
        return (3, "Esperando al autor", "rv-wait", days)
    if turn == "me":
        return (1, "Ha contestado: te toca", "rv-me", days_since(r.get("last_author"), now))
    return (1, "Sin revisar todavía", "rv-me", days_since(r.get("updated"), now))


def review_view(reviews, notes, now):
    """The "Revisiones" tab: PRs assigned to the user for review, whether the
    author answered, and how long they have waited."""
    rows = sorted(((review_status(r, now), r) for r in reviews),
                  key=lambda x: (x[0][0], -(x[0][3] or 0)))
    body = "".join(f"""
<tr>
  <td class="num"><a href="{e(r['url'])}">#{r['number']}</a></td>
  <td class="title">{e(strip_emoji(r['title']))}<br><span class="muted">{e(r['author'] or '?')}</span></td>
  <td>{e(VERDICT.get(r.get('verdict'), '—'))}</td>
  <td><span class="tag {css}">{e(label)}</span></td>
  <td class="narrow">{'—' if days is None else ('hoy' if days == 0 else f'{days} d')}</td>
  <td class="next">{e((notes.get(r['number']) or notes.get(str(r['number'])) or {}).get('next', ''))}</td>
</tr>""" for (_, label, css, days), r in rows)
    n_close = sum(1 for (k, _, css, _), _ in rows if k == 0 and css == "rv-close")
    n_ci = sum(1 for (k, _, css, _), _ in rows if k == 0 and css == "rv-warn")
    n_me = sum(1 for (k, *_), _ in rows if k == 1)
    return n_me + n_close + n_ci, f"""
<p class="muted log-intro">PRs de otras personas asignadas a ti o con tu revisión pedida.
Si pediste cambios y el autor no ha hecho nada en {CLOSE_DAYS} días, se cierra.
El CI de quien contribuye por primera vez espera aprobación en cada push.</p>
<section class="card"><h2>Revisiones ({len(rows)}) · te tocan {n_me} · CI por aprobar {n_ci} · para cerrar {n_close}</h2>
<div class="tablebox"><table class="reviews">
  <thead><tr><th>PR</th><th>Título / autor</th><th>Mi revisión</th><th>Estado</th>
  <th class="narrow">Esperando</th><th>Nota</th></tr></thead>
  <tbody>{body}</tbody>
</table></div></section>"""


def build():
    gh = json.loads((ROOT / "data" / "cache" / "github.json").read_text())
    notes = load_yaml("notes.yml", {})
    tasks = load_yaml("tasks.yml", [])
    log = load_yaml("log.yml", [])
    estimates = load_yaml("epic.yml", {})
    # Zones of each group and their issue estimate (scripts/zones.py).
    zones_data = load_yaml("zones.yml", {})
    zones = {z["issue"]: z for z in zones_data.get("groups", [])}
    cfg = gh["config"]
    repo, hub = cfg["repo"], cfg["hub_repo"]

    prs = []
    for p in gh["open_prs"]:
        p = dict(p, state=pr_state(p), note=notes.get(p["number"]))
        prs.append(p)
    prs.sort(key=lambda p: (STATE_ORDER[p["state"]], -p["number"]))

    # Board: tasks and PRs in columns
    open_ideas = [i for i in gh["ideas"] if i["open"]]
    columns = {k: [] for k, _ in BOARD}
    # Within a column: PRs to review, issues, my PRs, tasks, then merged PRs.
    now = dt.datetime.now(dt.timezone.utc)
    # External PRs where I asked for changes and the author has not answered
    # get no card each: one daily task lists them. When the author answers,
    # the turn is mine again and the PR gets its card back.
    pending_changes = [r for r in gh.get("reviews", [])
                       if r.get("external") and r.get("verdict") == "CHANGES_REQUESTED"
                       and r.get("turn") == "author"
                       and note_column(notes.get(r["number"])) != "hidden"]
    if pending_changes:
        columns["todo"].append(task_card({
            "title": f"Diario: ¿novedades en las PRs externas con cambios pedidos? ({len(pending_changes)})",
            "note": f"Si el autor contesta, la PR vuelve al tablero. Sin respuesta en {CLOSE_DAYS} días: cerrar.",
            "items": [f"#{r['number']} {r['author'] or '?'}: {days_since(r.get('changes_at'), now) or 0} d desde los cambios pedidos"
                      for r in sorted(pending_changes, key=lambda r: r.get("changes_at") or "")],
        }, repo))
    for r in gh.get("reviews", []):
        if r in pending_changes:
            continue
        # Waiting on the author goes to "Esperando" unless a note says otherwise.
        col = note_column(notes.get(r["number"]), "waiting" if r.get("turn") == "author" else "todo")
        if col != "hidden":
            columns[col].append(review_card(r, notes.get(r["number"])))
    # An issue one of my PRs closes shows on that PR's card instead.
    covered = {n for p in gh["open_prs"] + gh["merged_prs"] for n in p.get("closes") or []}
    for i in gh["issues"]:
        col = note_column(notes.get(i["number"]))
        if col != "hidden" and i["number"] not in covered:
            columns[col].append(issue_card(i, notes.get(i["number"])))
    for p in prs:
        columns[pr_column(p)].append(pr_card(p, repo))
    for t in tasks:
        col = task_column(t)
        if col != "done" or recent(t.get("done")):
            columns[col].append(task_card(t, repo))
    for p in gh["merged_prs"]:
        if recent(p["mergedAt"]):
            columns["done"].append(merged_card(p, repo))
    for i in open_ideas:
        columns["ideas"].append(idea_card(i))
    legend = "".join(f'<span class="k-{k}"><i></i>{label}</span>'
                     for k, label in (("idea", "Idea"), ("task", "Tarea"), ("issue", "Issue"), ("pr", "PR"),
                                      ("review", "Revisar"), ("merged", "Mergeada")))
    board_body = f'<div class="board-legend">{legend}</div><div class="board done-collapsed">' + "".join(
        f'<section class="bcol c-{k}" id="col-{k}"><h2>{label} <b>{len(columns[k])}</b>'
        + (f'<button type="button" class="col-toggle" aria-expanded="false" aria-controls="col-{k}" '
           f'title="Mostrar u ocultar lo terminado">Mostrar</button>' if k == "done" else "")
        + '</h2>'
        f'{IDEAS_HINT if k == "ideas" else ""}'
        f'<ul class="bcards">{"".join(columns[k]) or "<li class=empty>—</li>"}</ul></section>'
        for k, label in BOARD) + "</div>"

    merged = "".join(
        f'<li><a href="{e(p["url"])}">#{p["number"]}</a> {e(strip_emoji(p["title"]))} '
        f'<span class="muted" data-date="{e(p["mergedAt"])}"></span></li>' for p in gh["merged_prs"])
    issues = "".join(
        f'<li><a href="{e(i["url"])}">#{i["number"]}</a> {e(i["title"])}'
        f'{" · " + e(i["milestone"]) if i["milestone"] else ""}</li>' for i in gh["issues"])

    # PRs tab
    counts = Counter(p["state"] for p in prs)
    tiles = "".join(
        f'<button class="tile st-{k}" data-filter="{k}" aria-pressed="false">'
        f'<span class="tile-label"><i></i>{e(label)}</span><span class="tile-n">{counts.get(k, 0)}</span></button>'
        for k, label in STATES)
    prs_body = f"""
<div class="tiles" id="tiles">{tiles}</div>
<section class="card">
  <div class="card-top"><h2 id="prs-title">Todas las PRs abiertas ({len(prs)})</h2>
  <input type="search" id="search" placeholder="Buscar PR, título o nota" aria-label="Buscar"></div>
  {pr_table(prs, repo, "t-all")}
</section>
<div class="grid2">
  <section class="card"><h2>Mergeadas en los últimos {cfg["merged_days"]} días ({len(gh["merged_prs"])})</h2>
    <ul class="plain">{merged or "<li>—</li>"}</ul></section>
  <section class="card"><h2>Issues asignadas ({len(gh["issues"])})</h2>
    <ul class="plain">{issues or "<li>—</li>"}</ul></section>
</div>"""

    # Epic tab: an overview of every group, and one view per group
    ep = gh["epic"]
    states = (("merged", "Mergeadas"), ("open", "En revisión"), ("draft", "Draft"), ("closed", "Cerradas"))
    gstate = {"merged": "Mergeada", "open": "En revisión", "draft": "Draft", "closed": "Cerrada", "unknown": "?"}

    def estimate_of(g):
        # Estimated total of PRs: data/epic.yml when the group has an
        # entry, else the zone inventory (~issues, data/zones.yml).
        est = estimates.get(g["number"]) or {}
        if est.get("estimate"):
            return est
        zg = zones.get(g["number"])
        if zg and zg.get("issues"):
            return {"estimate": zg["issues"],
                    "note": "Inventario de zonas (~issues), sin estimación propia todavía",
                    "updated": zones_data.get("generated", "")}
        return {}

    def todo(g):
        # Estimated PRs not opened yet, never negative.
        est = estimate_of(g).get("estimate")
        return max(0, est - len(g["prs"])) if est else 0

    def group_bar(g):
        prs = g["prs"]
        count = Counter(p["state"] for p in prs)
        count["todo"] = todo(g)
        all_states = states + (("todo", "Por hacer (estimado)"),)
        bar = "".join(
            f'<span class="seg s-{k}" style="flex:{count.get(k, 0)}" title="{label}: {count.get(k, 0)}"></span>'
            for k, label in all_states)
        legend = "".join(
            f'<span class="legend"><i class="s-{k}"></i>{label} <b>{"~" if k == "todo" else ""}{count.get(k, 0)}</b></span>'
            for k, label in all_states if count.get(k, 0))
        return count, f'<div class="bar">{bar}</div><div class="legends">{legend}</div>'

    def group_summary(g):
        count = Counter(p["state"] for p in g["prs"])
        n, left = len(g["prs"]), todo(g)
        if not n and not left:
            return "Sin empezar"
        done = round(100 * count.get("merged", 0) / (n + left))
        prs_txt = f'{n} {"PR" if n == 1 else "PRs"}'
        return (f'{done}% mergeadas · {prs_txt} + ~{left} por hacer' if left
                else f'{done}% mergeadas · {prs_txt}')

    def group_view(g):
        prs = g["prs"]
        _, bar = group_bar(g)
        est = estimate_of(g)
        est_html = (f'<p class="muted est">Estimación: ~{est["estimate"]} PRs en total '
                    f'({e(str(est.get("updated", "")))}). {e(est.get("note", ""))}</p>') if est.get("estimate") else ""
        drift = [p for p in prs
                 if (p["state"] == "merged" and p["table_state"] != "Merged")
                 or (p["state"] == "open" and p["table_state"] == "Draft")]
        drift_html = (
            f'<details class="warn"><summary>La tabla de <a href="{e(g["url"])}">#{g["number"]}</a> '
            f'tiene {len(drift)} filas con el estado desactualizado</summary><p>'
            + ", ".join(f'<a href="{e(p.get("url", ""))}">#{p["number"]}</a> '
                        f'({e(p["table_state"])} → {e(p["state"])})' for p in drift)
            + "</p></details>") if drift else ""
        rows = "".join(
            f'<tr><td class="num"><a href="{e(p.get("url", ""))}">#{p["number"]}</a></td>'
            f'<td class="title">{e(p["area"])}</td><td><span class="gst s-{p["state"]}">{gstate.get(p["state"], p["state"])}</span></td></tr>'
            for p in sorted(prs, key=lambda p: ({"open": 0, "draft": 1, "merged": 2}.get(p["state"], 3), -p["number"])))
        table = (f'<div class="tablebox"><table><thead><tr><th>PR</th><th>Área</th><th>Estado</th></tr></thead>'
                 f'<tbody>{rows}</tbody></table></div>') if prs else '<p class="muted">Todavía no tiene PRs.</p>'
        zg = zones.get(g["number"])
        zone_rows = "".join(
            f'<tr><td class="title"><code>{e(z["zone"])}</code></td>'
            f'<td class="muted">{"<br>".join(e(f) for f in z["files"])}</td>'
            f'<td class="num">{z["uses"]}</td><td class="num">~{z["issues"]}</td></tr>'
            for z in sorted(zg["zones"], key=lambda z: -z["uses"])) if zg else ""
        zones_html = (
            f'<section class="card"><h2>Zonas ({len(zg["zones"])}) · ~{zg["issues"]} issues</h2>'
            f'<p class="muted est">Inventario de develop ({e(str(zones_data.get("generated", "")))}): '
            f'una zona es una carpeta, o un archivo si la carpeta tiene muchos. '
            f'Estimación: una issue por cada {zg["per_issue"]} usos de la zona. Orientativo.</p>'
            f'<div class="tablebox"><table><thead><tr><th>Zona</th><th>Archivos</th><th>Usos</th><th>Issues</th></tr></thead>'
            f'<tbody>{zone_rows}</tbody></table></div></section>') if zg and zg["zones"] else ""
        return f"""
<div class="view" id="v-epica-{g['number']}">
<p class="back"><a href="#epica">← Todos los grupos</a></p>
<section class="card">
  <h2><a href="{e(g['url'])}">#{g['number']}</a> {e(g['title'])}</h2>
  <p class="muted">{group_summary(g)}</p>
  {bar if prs or todo(g) else ''}
  {est_html}
  {drift_html}
</section>
<section class="card"><h2>PRs del grupo ({len(prs)})</h2>{table}</section>
{zones_html}
</div>"""

    group_rows = "".join(
        f'<li class="g-{g["state"]}"><a class="gname" href="#epica-{g["number"]}">'
        f'<span class="num">#{g["number"]}</span> {e(g["title"])}</a>'
        f'<span class="muted">{group_summary(g)}'
        f'{f" · {len(zones[g['number']]['zones'])} zonas, ~{zones[g['number']]['issues']} issues" if zones.get(g["number"]) else ""}</span>{group_bar(g)[1] if g["prs"] or todo(g) else ""}</li>'
        for g in ep["groups"])
    all_prs = [p for g in ep["groups"] for p in g["prs"]]
    all_count = Counter(p["state"] for p in all_prs)
    started = sum(1 for g in ep["groups"] if g["prs"])
    all_todo = sum(todo(g) for g in ep["groups"])
    epic_body = f"""
<section class="card">
  <h2><a href="{e(ep['url'])}">#{e(str(cfg['epic']))}</a> {e(ep['title'])}</h2>
  <p class="muted">{len(ep['groups'])} grupos, {started} empezados. {all_count.get('merged', 0)} de {len(all_prs)} PRs mergeadas en total{f", y ~{all_todo} más por hacer en los grupos con plan" if all_todo else ""}.{f" Inventario por zonas: ~{sum(z['issues'] for z in zones.values())} issues en los grupos que quedan." if zones else ""}</p>
</section>
<section class="card"><h2>Grupos</h2><ol class="groups">{group_rows}</ol></section>"""
    group_views = "".join(group_view(g) for g in ep["groups"])
    merged_total = all_count.get("merged", 0)

    log_total, log_body = log_view(gh.get("log_prs", gh["merged_prs"]),
                                   log + [t for t in tasks if t.get("status") == "done"], repo)
    reviewed = load_json("reviewed.json", [])
    log_body = reviewed_table(reviewed) + log_body
    log_body = (f'<p class="muted log-intro">Lo hecho desde el {e(cfg.get("log_since", ""))}: '
                f'PRs mergeadas y tareas terminadas, por meses.</p>' + log_body)

    rv_count, reviews_body = review_view(gh["reviews"], notes, dt.datetime.now(dt.timezone.utc))

    new_idea = f"https://github.com/{hub}/issues/new"

    n_doing = len(columns["doing"])
    refresh = f"https://github.com/{hub}/actions/workflows/hub.yml"
    page = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Hub de Eva</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Work+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap">
<style>{CSS}</style></head>
<body>
<header class="top">
  <div class="top-in">
    <div><h1>Hub de Eva</h1>
      <p class="muted">Datos de GitHub <span data-date="{e(gh['generated_at'])}"></span> ·
      <a href="{e(refresh)}">Actualizar ahora</a> · <a href="{e(new_idea)}">Nueva idea</a></p></div>
    <nav role="tablist">
      <a role="tab" href="#tablero">Tablero <b>{n_doing}</b></a>
      <a role="tab" href="#prs">PRs <b>{len(prs)}</b></a>
      <a role="tab" href="#revisiones">Revisiones <b>{rv_count}</b></a>
      <a role="tab" href="#epica">Épica DS <b>{merged_total}</b></a>
      <a role="tab" href="#registro">Registro <b>{log_total}</b></a>
    </nav>
  </div>
</header>
<main>
  <div class="view" id="v-tablero">{board_body}</div>
  <div class="view" id="v-prs">{prs_body}</div>
  <div class="view" id="v-revisiones">{reviews_body}</div>
  <div class="view" id="v-epica">{epic_body}</div>
  <div class="view" id="v-registro">{log_body}</div>
  {group_views}
</main>
<script>{JS}</script>
</body></html>"""

    out = ROOT / "site" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(page)
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    build()
