#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calcetto.py - gestione del gruppo calcetto del venerdi.

Archivio: SQLite (calcetto.db).
Le valutazioni sono Elo interni e vengono ricalcolate ogni volta dallo storico:
correggere un risultato passato e' sempre sicuro e non lascia stati incoerenti.

Comandi principali:
  python3 calcetto.py import
  python3 calcetto.py add "Mario Rossi" --voto 7 --ruolo DIF
  python3 calcetto.py week 2026-12-04 --result 6-4
  python3 calcetto.py result 2026-12-04 6-4
  python3 calcetto.py show 2026-12-04
  python3 calcetto.py classifica
  python3 calcetto.py export
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import glob
import hashlib
import io
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
from datetime import datetime
from itertools import combinations
from statistics import mean

BASE_DIR = os.environ.get("CALCETTO_HOME", os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("CALCETTO_DB", os.path.join(BASE_DIR, "calcetto.db"))
PLAYERS_CSV = os.path.join(BASE_DIR, "giocatori.csv")
WEEKS_DIR = os.path.join(BASE_DIR, "settimane")
EXPORT_DIR = os.path.join(BASE_DIR, "export")
SHEETS_DIR = os.path.join(BASE_DIR, "formazioni")
FIRST_GK_FILE = os.path.join(BASE_DIR, "primo_porta.txt")
BACKUP_DIR = os.path.join(BASE_DIR, "backup")

START_ELO = 1500.0
ELO_PER_VOTE = 100.0
K_NORMAL = 24.0
K_PROVISIONAL = 40.0
PROVISIONAL_MATCHES = 5

ROLES = ("DIF", "CEN", "ATT")
TEAM_NAMES = {"A": "Bianca", "B": "Scura"}  # A/B restano i codici interni
ROLE_ORDER = {"DIF": 0, "CEN": 1, "ATT": 2, "": 3}
ROLE_WEIGHT = 8.0      # punti Elo di penalita' per ogni ruolo sbilanciato
REPEAT_WEIGHT = 2.0    # punti Elo per ogni giocatore confermato nella stessa squadra
BALANCE_TOLERANCE = 6.0  # punti Elo entro cui ruoli e varieta' fanno da spareggio

GIORNI = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
MESI = [
    "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
    "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
]


# --------------------------------------------------------------------------- #
# utilita'
# --------------------------------------------------------------------------- #

def die(msg: str) -> None:
    print(f"Errore: {msg}", file=sys.stderr)
    sys.exit(1)


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.casefold().split())


def vote_to_elo(v: float) -> float:
    return START_ELO + (float(v) - 5.0) * ELO_PER_VOTE


def elo_to_vote(e: float) -> float:
    return 5.0 + (e - START_ELO) / ELO_PER_VOTE


def fmt_vote(e: float) -> str:
    return f"{elo_to_vote(e):.1f}"


def parse_date(s: str) -> str:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    die(f"Data non valida: {s!r}. Usa AAAA-MM-GG oppure GG/MM/AAAA.")


def parse_score(s: str) -> tuple[int, int]:
    s = s.strip().replace(":", "-").replace("\u2013", "-").replace("\u2014", "-")
    parts = [p for p in re.split(r"[-\s]+", s) if p]
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        die(f"Risultato non valido: {s!r}. Usa il formato GOL_BIANCA-GOL_SCURA, es. 6-4.")
    return int(parts[0]), int(parts[1])


def valid_role(role: str) -> str:
    role = (role or "").strip().upper()
    if role and role not in ROLES:
        die(f"Ruolo non valido: {role!r}. Valori ammessi: {', '.join(ROLES)} (oppure vuoto).")
    return role


# --------------------------------------------------------------------------- #
# database
# --------------------------------------------------------------------------- #

def connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS players (
            id         INTEGER PRIMARY KEY,
            key        TEXT NOT NULL UNIQUE,
            name       TEXT NOT NULL,
            aliases    TEXT NOT NULL DEFAULT '',
            base_elo   REAL NOT NULL,
            role       TEXT NOT NULL DEFAULT '',
            role2      TEXT NOT NULL DEFAULT '',
            note       TEXT NOT NULL DEFAULT '',
            active     INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS matches (
            id         INTEGER PRIMARY KEY,
            played_on  TEXT NOT NULL UNIQUE,
            score_a    INTEGER,
            score_b    INTEGER,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS match_players (
            match_id  INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            side      TEXT NOT NULL CHECK (side IN ('A', 'B')),
            PRIMARY KEY (match_id, player_id),
            FOREIGN KEY (match_id) REFERENCES matches(id) ON DELETE CASCADE,
            FOREIGN KEY (player_id) REFERENCES players(id)
        );

        CREATE INDEX IF NOT EXISTS idx_match_players_match ON match_players(match_id);
        """
    )
    conn.commit()


def backup_db() -> None:
    if not os.path.exists(DB_PATH):
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(BACKUP_DIR, f"calcetto-{stamp}.db")
    shutil.copy2(DB_PATH, dst)
    old = sorted(glob.glob(os.path.join(BACKUP_DIR, "calcetto-*.db")))
    for path in old[:-40]:
        try:
            os.remove(path)
        except OSError:
            pass


def load_players(conn: sqlite3.Connection) -> dict[int, dict]:
    return {row["id"]: dict(row) for row in conn.execute("SELECT * FROM players")}


def find_player(conn: sqlite3.Connection, raw: str) -> dict | None:
    key = norm_name(raw)
    for row in conn.execute("SELECT * FROM players WHERE active = 1"):
        candidates = [row["name"]] + [
            a for a in (row["aliases"] or "").split(",") if a.strip()
        ]
        if key in {norm_name(c) for c in candidates}:
            return dict(row)
    return None


# --------------------------------------------------------------------------- #
# valutazioni (Elo ricalcolato dallo storico)
# --------------------------------------------------------------------------- #

def compute_ratings(conn: sqlite3.Connection) -> dict:
    players = load_players(conn)
    elo = {pid: float(p["base_elo"]) for pid, p in players.items()}
    played = {pid: 0 for pid in players}
    wins = {pid: 0 for pid in players}
    draws = {pid: 0 for pid in players}
    losses = {pid: 0 for pid in players}
    history = []

    matches = conn.execute(
        "SELECT * FROM matches WHERE score_a IS NOT NULL AND score_b IS NOT NULL "
        "ORDER BY played_on, id"
    ).fetchall()

    for m in matches:
        rows = conn.execute(
            "SELECT player_id, side FROM match_players WHERE match_id = ?", (m["id"],)
        ).fetchall()
        sides = {"A": [], "B": []}
        for r in rows:
            sides[r["side"]].append(r["player_id"])
        if not sides["A"] or not sides["B"]:
            continue

        avg_a = mean(elo[p] for p in sides["A"])
        avg_b = mean(elo[p] for p in sides["B"])
        exp_a = 1.0 / (1.0 + 10 ** ((avg_b - avg_a) / 400.0))
        sa, sb = int(m["score_a"]), int(m["score_b"])
        score_a = 1.0 if sa > sb else 0.0 if sa < sb else 0.5
        margin = 1.0 + 0.1 * min(max(abs(sa - sb) - 1, 0), 3)

        before = dict(elo)
        for side, score, expected in (("A", score_a, exp_a), ("B", 1 - score_a, 1 - exp_a)):
            for pid in sides[side]:
                k = K_PROVISIONAL if played[pid] < PROVISIONAL_MATCHES else K_NORMAL
                elo[pid] += k * (score - expected) * margin
                played[pid] += 1

        for pid in sides["A"]:
            if score_a == 1:
                wins[pid] += 1
            elif score_a == 0.5:
                draws[pid] += 1
            else:
                losses[pid] += 1
        for pid in sides["B"]:
            if score_a == 0:
                wins[pid] += 1
            elif score_a == 0.5:
                draws[pid] += 1
            else:
                losses[pid] += 1

        for pid in sides["A"] + sides["B"]:
            history.append(
                {
                    "match_id": m["id"],
                    "played_on": m["played_on"],
                    "player_id": pid,
                    "before": before[pid],
                    "after": elo[pid],
                    "delta": elo[pid] - before[pid],
                }
            )

    return {
        "elo": elo,
        "played": played,
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "history": history,
    }


# --------------------------------------------------------------------------- #
# scelta delle squadre
# --------------------------------------------------------------------------- #

def get_last_teams(conn: sqlite3.Connection) -> tuple[set[int], set[int]] | None:
    m = conn.execute("SELECT id FROM matches ORDER BY played_on DESC, id DESC LIMIT 1").fetchone()
    if not m:
        return None
    rows = conn.execute(
        "SELECT player_id, side FROM match_players WHERE match_id = ?", (m["id"],)
    ).fetchall()
    sides = {"A": set(), "B": set()}
    for r in rows:
        sides[r["side"]].add(r["player_id"])
    if not sides["A"] or not sides["B"]:
        return None
    return sides["A"], sides["B"]


def pick_teams(
    conn: sqlite3.Connection,
    ids: list[int],
    elo: dict[int, float],
    last: tuple[set[int], set[int]] | None,
    seed: str,
    groups: list[set[int]] | None = None,
) -> tuple[set[int], set[int], float, float]:
    roles = {
        r["id"]: (r["role"] or "").upper()
        for r in conn.execute("SELECT id, role FROM players")
    }
    ids = sorted(ids)
    anchor = ids[0]  # fissa il primo giocatore in A: 126 split invece di 252
    groups = groups or []
    candidates = []

    for combo in combinations(ids, 5):
        if anchor not in combo:
            continue
        a = set(combo)
        if any(not (g <= a or g.isdisjoint(a)) for g in groups):
            continue
        b = set(ids) - a
        avg_a = mean(elo[p] for p in a)
        avg_b = mean(elo[p] for p in b)

        role_penalty = 0
        for role in ROLES:
            ca = sum(1 for p in a if roles.get(p) == role)
            cb = sum(1 for p in b if roles.get(p) == role)
            role_penalty += abs(ca - cb)
        repeat_penalty = max(len(a & last[0]), len(a & last[1])) if last else 0
        candidates.append(
            (abs(avg_a - avg_b), role_penalty, repeat_penalty, a, b, avg_a, avg_b)
        )

    if not candidates:
        if groups:
            die("Nessuna divisione rispetta i vincoli di questa settimana.")
        die("Impossibile dividere i giocatori in due squadre da 5.")

    # Prima la forza: si guardano solo le divisioni entro BALANCE_TOLERANCE
    # dal miglior equilibrio possibile, poi ruoli e varieta' fanno da spareggio.
    best_elo = min(c[0] for c in candidates)
    best = None
    for elo_diff, role_penalty, repeat_penalty, a, b, avg_a, avg_b in candidates:
        if elo_diff > best_elo + BALANCE_TOLERANCE:
            continue
        jitter = int(
            hashlib.sha1(f"{seed}|{','.join(map(str, sorted(a)))}".encode()).hexdigest()[:10],
            16,
        ) / 1e13
        score = ROLE_WEIGHT * role_penalty + REPEAT_WEIGHT * repeat_penalty + jitter
        if best is None or score < best[0]:
            best = (score, a, b, avg_a, avg_b)

    return best[1], best[2], best[3], best[4]


def load_first_gk() -> set[str]:
    """Nomi che, quando presenti, partono in porta per primi."""
    if not os.path.exists(FIRST_GK_FILE):
        return set()
    names = set()
    with open(FIRST_GK_FILE, encoding="utf-8-sig") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                names.add(norm_name(line))
    return names


def gk_rotation(ordered: list[int]) -> list[int]:
    """Turni in porta nello stesso ordine in cui la squadra viene stampata."""
    return ordered + ordered  # 10 turni: ognuno in porta esattamente 2 volte


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #

def render_match(
    conn: sqlite3.Connection, match_id: int, with_gk: bool = False, show_header: bool = True
) -> None:
    m = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not m:
        die(f"Partita non trovata (id {match_id}).")

    ratings = compute_ratings(conn)
    elo = ratings["elo"]
    players = load_players(conn)
    rows = conn.execute(
        "SELECT player_id, side FROM match_players WHERE match_id = ?", (match_id,)
    ).fetchall()
    sides = {"A": [], "B": []}
    for r in rows:
        sides[r["side"]].append(r["player_id"])

    if show_header:
        d = datetime.strptime(m["played_on"], "%Y-%m-%d").date()
        print(f"Partita del {m['played_on']} ({GIORNI[d.weekday()]})")
        if m["score_a"] is not None and m["score_b"] is not None:
            print(
                f"Risultato: Squadra Bianca {m['score_a']} - "
                f"{m['score_b']} Squadra Scura"
            )
        else:
            print("Risultato: non ancora registrato")
        print()

    avgs = {}
    ordered_teams = {}
    first_gk = load_first_gk()
    for side in ("A", "B"):
        team = sides[side]
        avg = mean(elo[p] for p in team) if team else START_ELO
        avgs[side] = avg
        print(f"Squadra {TEAM_NAMES[side]} - media voto {fmt_vote(avg)}")
        ordered = sorted(
            team,
            key=lambda p: (
                0 if norm_name(players[p]["name"]) in first_gk else 1,
                ROLE_ORDER.get((players[p]["role"] or "").upper(), 3),
                -elo[p],
                p,
            ),
        )
        ordered_teams[side] = ordered
        for i, pid in enumerate(ordered, 1):
            p = players[pid]
            role = (p["role"] or "-").upper()
            print(f"  {i}. {p['name']:<22} {role:<4} {fmt_vote(elo[pid])}")
        print()

    exp_a = 1.0 / (1.0 + 10 ** ((avgs["B"] - avgs["A"]) / 400.0))
    print(
        f"Equilibrio: Bianca {round(exp_a * 100)}% - Scura {round((1 - exp_a) * 100)}% "
        f"(differenza {abs(avgs['A'] - avgs['B']):.0f} punti Elo)"
    )

    counts = {}
    for side in ("A", "B"):
        c = {r: 0 for r in ROLES}
        for pid in sides[side]:
            role = (players[pid]["role"] or "").upper()
            if role in c:
                c[role] += 1
        counts[side] = c
    print(
        "Ruoli: "
        + " | ".join(
            f"{TEAM_NAMES[side]} " + "/".join(f"{counts[side][r]}{r[0]}" for r in ROLES)
            for side in ("A", "B")
        )
    )

    if with_gk:
        print()
        print("Porta (10 turni da 9', 2 turni a testa, nell'ordine della lista):")
        rot_a = gk_rotation(ordered_teams["A"])
        rot_b = gk_rotation(ordered_teams["B"])
        for i in range(10):
            start, end = i * 9, (i + 1) * 9
            print(
                f"  {i + 1:>2}. {start:>2}'-{end:>3}'   "
                f"Bianca: {players[rot_a[i]]['name']:<18} "
                f"Scura: {players[rot_b[i]]['name']}"
            )
    print()


def write_sheet(conn: sqlite3.Connection, match_id: int) -> str:
    """Scrive la distinta della partita in formazioni/AAAA-MM-GG.txt."""
    m = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not m:
        die(f"Partita non trovata (id {match_id}).")
    d = datetime.strptime(m["played_on"], "%Y-%m-%d").date()
    os.makedirs(SHEETS_DIR, exist_ok=True)
    path = os.path.join(SHEETS_DIR, f"{m['played_on']}.txt")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        render_match(conn, match_id, with_gk=True, show_header=False)

    header = (
        "CALCETTO DEL VENERDÌ\n"
        f"{GIORNI[d.weekday()].capitalize()} {d.day} {MESI[d.month - 1]} {d.year} - ore 17:00\n"
        + "=" * 52 + "\n\n"
    )
    footer = "\nRisultato: Bianca ___ - ___ Scura\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + buf.getvalue() + footer)
    return path


# --------------------------------------------------------------------------- #
# import / anagrafica
# --------------------------------------------------------------------------- #

HEADER_MAP = {
    "nome": "nome",
    "name": "nome",
    "giocatore": "nome",
    "punteggio": "voto",
    "voto": "voto",
    "rating": "voto",
    "forza": "voto",
    "ruolo": "ruolo",
    "posizione": "ruolo",
    "role": "ruolo",
    "ruolo_alternativo": "ruolo2",
    "ruolo2": "ruolo2",
    "secondo_ruolo": "ruolo2",
    "note": "note",
    "nota": "note",
    "alias": "alias",
    "soprannome": "alias",
}


def read_player_csv(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return []
    sample = "\n".join(lines)[:4096]
    delim = ";" if sample.count(";") > sample.count(",") else ","
    rows = list(csv.reader(lines, delimiter=delim))

    first = [norm_name(c).replace(" ", "_") for c in rows[0]]
    has_header = "nome" in first
    header = [HEADER_MAP.get(c, c) for c in first] if has_header else ["nome", "voto", "ruolo", "ruolo2", "note"]
    data = rows[1:] if has_header else rows

    out = []
    for row in data:
        if not row or not any(c.strip() for c in row):
            continue
        rec = {}
        for i, value in enumerate(row):
            if i < len(header):
                rec[header[i]] = value.strip()
        nome = rec.get("nome", "").strip()
        if not nome:
            continue
        try:
            voto = float(str(rec.get("voto", "")).replace(",", "."))
        except ValueError:
            die(f"Punteggio mancante o non numerico per {nome!r}.")
        if not 1 <= voto <= 10:
            die(f"Punteggio fuori scala per {nome!r}: {voto} (ammesso 1-10).")
        out.append(
            {
                "nome": nome,
                "voto": voto,
                "ruolo": valid_role(rec.get("ruolo", "")),
                "ruolo2": valid_role(rec.get("ruolo2", "")),
                "note": rec.get("note", ""),
                "alias": rec.get("alias", ""),
            }
        )
    return out


def cmd_import(args) -> None:
    path = args.file or PLAYERS_CSV
    if not os.path.exists(path):
        die(f"File non trovato: {path}")
    rows = read_player_csv(path)
    if not rows:
        die(f"Nessun giocatore valido in {path}.")
    backup_db()
    conn = connect()
    added = updated = 0
    now = datetime.now().isoformat(timespec="seconds")
    for r in rows:
        key = norm_name(r["nome"])
        exists = conn.execute("SELECT id FROM players WHERE key = ?", (key,)).fetchone()
        conn.execute(
            """
            INSERT INTO players (key, name, aliases, base_elo, role, role2, note, active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(key) DO UPDATE SET
                name = excluded.name,
                aliases = excluded.aliases,
                base_elo = excluded.base_elo,
                role = excluded.role,
                role2 = excluded.role2,
                note = excluded.note,
                active = 1
            """,
            (
                key,
                r["nome"],
                r["alias"],
                vote_to_elo(r["voto"]),
                r["ruolo"],
                r["ruolo2"],
                r["note"],
                now,
            ),
        )
        if exists:
            updated += 1
        else:
            added += 1
    conn.commit()
    print(f"Importati: {added} nuovi, {updated} aggiornati (file: {path}).")


def cmd_add(args) -> None:
    voto = float(args.voto)
    if not 1 <= voto <= 10:
        die("Il voto deve essere tra 1 e 10.")
    backup_db()
    conn = connect()
    key = norm_name(args.nome)
    now = datetime.now().isoformat(timespec="seconds")
    exists = conn.execute("SELECT id FROM players WHERE key = ?", (key,)).fetchone()
    conn.execute(
        """
        INSERT INTO players (key, name, aliases, base_elo, role, role2, note, active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(key) DO UPDATE SET
            name = excluded.name,
            aliases = excluded.aliases,
            base_elo = excluded.base_elo,
            role = excluded.role,
            role2 = excluded.role2,
            note = excluded.note,
            active = 1
        """,
        (
            key,
            args.nome.strip(),
            args.alias,
            vote_to_elo(voto),
            valid_role(args.ruolo),
            valid_role(args.ruolo2),
            args.note,
            now,
        ),
    )
    conn.commit()
    print(f"{'Aggiornato' if exists else 'Aggiunto'}: {args.nome} (voto {voto:g}).")


# --------------------------------------------------------------------------- #
# partite
# --------------------------------------------------------------------------- #

def apply_result(conn: sqlite3.Connection, match: sqlite3.Row, score: str) -> None:
    sa, sb = parse_score(score)
    conn.execute("UPDATE matches SET score_a = ?, score_b = ? WHERE id = ?", (sa, sb, match["id"]))
    conn.commit()


def read_names(path: str) -> list[str]:
    if not os.path.exists(path):
        die(
            f"File nomi non trovato: {path}\n"
            f"Crealo con un nome per riga, oppure passa --names FILE."
        )
    names = []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            line = re.sub(r"^\s*\d+[.)]\s*", "", line)
            if line:
                names.append(line)
    return names


def read_constraints(names_path: str, conn: sqlite3.Connection) -> list[set[int]]:
    """Legge settimane/DATA.vincoli.txt.

    Ogni riga del tipo 'Mario = Luca = Carlo' (oppure 'Mario + Luca + Carlo')
    significa che quei giocatori devono finire nella stessa squadra. I gruppi
    che si sovrappongono vengono uniti.
    """
    if not names_path.endswith(".txt"):
        return []
    path = names_path[:-4] + ".vincoli.txt"
    if not os.path.exists(path):
        return []

    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    nodes: set[int] = set()
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = [p.strip() for p in re.split(r"[=+]", line) if p.strip()]
            if len(parts) < 2:
                die(f"Vincolo non valido in {path}: {line!r} (usa 'Nome = Nome').")
            resolved = []
            for name in parts:
                row = find_player(conn, name)
                if not row:
                    die(f"Vincolo: giocatore non trovato {name!r}.")
                resolved.append(row["id"])
            for pid in resolved:
                nodes.add(pid)
            for x, y in zip(resolved, resolved[1:]):
                union(x, y)

    grouped: dict[int, set[int]] = {}
    for pid in nodes:
        grouped.setdefault(find(pid), set()).add(pid)
    return [g for g in grouped.values() if len(g) > 1]


def cmd_week(args) -> None:
    date = parse_date(args.data)
    conn = connect()

    existing = conn.execute("SELECT * FROM matches WHERE played_on = ?", (date,)).fetchone()
    if existing:
        if not args.replace:
            die(
                f"Esiste gia' una partita per il {date}. Usa 'show {date}' "
                f"oppure aggiungi --replace per rigenerarla."
            )
        backup_db()
        if existing["score_a"] is not None:
            print(
                f"Attenzione: elimino la partita del {date} con il risultato "
                f"{existing['score_a']}-{existing['score_b']}."
            )
        else:
            print(f"Rigenero la partita del {date}.")
        conn.execute("DELETE FROM matches WHERE id = ?", (existing["id"],))
        conn.commit()
        print()

    pending = conn.execute(
        "SELECT * FROM matches WHERE score_a IS NULL OR score_b IS NULL "
        "ORDER BY played_on DESC, id DESC LIMIT 1"
    ).fetchone()

    if pending and not args.result:
        die(
            f"Manca il risultato della partita del {pending['played_on']}.\n"
            f"Rilancia aggiungendo --result GOL_BIANCA-GOL_SCURA (es. --result 6-4)."
        )
    if args.result:
        if not pending:
            die("Non c'e' nessuna partita in attesa di risultato.")
        backup_db()
        apply_result(conn, pending, args.result)
        print(f"Risultato registrato per il {pending['played_on']}: {args.result}")
        print()

    path = args.names or os.path.join(WEEKS_DIR, f"{date}.txt")
    names = read_names(path)
    if len(names) != 10:
        die(f"Servono esattamente 10 nomi, trovati {len(names)} in {path}.")

    ids, missing = [], []
    for raw in names:
        row = find_player(conn, raw)
        if row:
            ids.append(row["id"])
        else:
            missing.append(raw)
    if missing:
        die(
            "Giocatori non presenti in archivio: "
            + ", ".join(missing)
            + "\nAggiungili con: python3 calcetto.py add \"Nome\" --voto 6 --ruolo DIF"
        )
    if len(set(ids)) != 10:
        die("Ci sono nomi duplicati nella lista.")

    groups = read_constraints(path, conn)
    for group in groups:
        if not group <= set(ids):
            die("I vincoli citano giocatori che non sono tra i 10 di questa settimana.")
    if groups:
        people = load_players(conn)
        labels = [" = ".join(people[p]["name"] for p in sorted(g)) for g in groups]
        print("Vincoli: " + " | ".join(labels))
        print()

    ratings = compute_ratings(conn)
    last = get_last_teams(conn)
    a, b, avg_a, avg_b = pick_teams(conn, ids, ratings["elo"], last, date, groups)

    now = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO matches (played_on, created_at) VALUES (?, ?)", (date, now)
    )
    match_id = cur.lastrowid
    for side, team in (("A", a), ("B", b)):
        for pid in team:
            conn.execute(
                "INSERT INTO match_players (match_id, player_id, side) VALUES (?, ?, ?)",
                (match_id, pid, side),
            )
    conn.commit()

    export_all(conn)
    render_match(conn, match_id, with_gk=True)
    print(f"Distinta scritta in {write_sheet(conn, match_id)}")


def cmd_result(args) -> None:
    date = parse_date(args.data)
    conn = connect()
    m = conn.execute("SELECT * FROM matches WHERE played_on = ?", (date,)).fetchone()
    if not m:
        die(f"Nessuna partita trovata per il {date}.")
    backup_db()
    apply_result(conn, m, args.punteggio)

    ratings = compute_ratings(conn)
    players = load_players(conn)
    print(f"Risultato aggiornato per il {date}: {args.punteggio}")
    print()
    for h in ratings["history"]:
        if h["match_id"] != m["id"]:
            continue
        p = players[h["player_id"]]
        print(
            f"  {p['name']:<22} {fmt_vote(h['before'])} -> {fmt_vote(h['after'])} "
            f"({h['delta']:+.1f} Elo)"
        )
    print()
    export_all(conn)


def cmd_show(args) -> None:
    date = parse_date(args.data)
    conn = connect()
    m = conn.execute("SELECT * FROM matches WHERE played_on = ?", (date,)).fetchone()
    if not m:
        die(f"Nessuna partita trovata per il {date}.")
    render_match(conn, m["id"], with_gk=args.gk)


def cmd_sheet(args) -> None:
    date = parse_date(args.data)
    conn = connect()
    m = conn.execute("SELECT * FROM matches WHERE played_on = ?", (date,)).fetchone()
    if not m:
        die(f"Nessuna partita trovata per il {date}.")
    print(f"Distinta scritta in {write_sheet(conn, m['id'])}")


def cmd_classifica(args) -> None:
    conn = connect()
    ratings = compute_ratings(conn)
    players = load_players(conn)
    rows = [p for p in players.values() if p["active"]]
    rows.sort(key=lambda p: -ratings["elo"][p["id"]])
    print(f"{'#':>2}  {'Nome':<24} {'Voto':>4}  {'Ruolo':<5} {'PG':>3} {'V':>2} {'N':>2} {'P':>2}")
    print("-" * 60)
    for i, p in enumerate(rows, 1):
        pid = p["id"]
        print(
            f"{i:>2}. {p['name']:<24} {fmt_vote(ratings['elo'][pid]):>4}  "
            f"{(p['role'] or '-'):<5} {ratings['played'][pid]:>3} "
            f"{ratings['wins'][pid]:>2} {ratings['draws'][pid]:>2} {ratings['losses'][pid]:>2}"
        )
    print()


def cmd_stato(args) -> None:
    conn = connect()
    ratings = compute_ratings(conn)
    players = load_players(conn)
    active = [p for p in players.values() if p["active"]]
    print(f"Archivio: {DB_PATH}")
    print(f"Giocatori attivi: {len(active)}")
    last = conn.execute(
        "SELECT * FROM matches ORDER BY played_on DESC, id DESC LIMIT 1"
    ).fetchone()
    if not last:
        print("Nessuna partita registrata: importa i giocatori e lancia 'week'.")
        return

    print(f"Ultima partita: {last['played_on']}", end="")
    if last["score_a"] is None:
        print(" - risultato MANCANTE")
    else:
        print(f" - Bianca {last['score_a']} : {last['score_b']} Scura")

    rows = conn.execute(
        "SELECT player_id, side FROM match_players WHERE match_id = ?", (last["id"],)
    ).fetchall()
    sides = {"A": [], "B": []}
    for r in rows:
        sides[r["side"]].append(players[r["player_id"]]["name"])
    print("  Bianca: " + ", ".join(sorted(sides["A"])))
    print("  Scura: " + ", ".join(sorted(sides["B"])))

    print()
    print("Classifica attuale:")
    for i, p in enumerate(sorted(active, key=lambda p: -ratings["elo"][p["id"]]), 1):
        pid = p["id"]
        print(
            f"  {i:>2}. {p['name']:<22} {fmt_vote(ratings['elo'][pid]):>4}  "
            f"{(p['role'] or '-'):<4}  {ratings['played'][pid]} partite"
        )

    pending = conn.execute(
        "SELECT * FROM matches WHERE score_a IS NULL OR score_b IS NULL "
        "ORDER BY played_on DESC, id DESC LIMIT 1"
    ).fetchone()
    print()
    if pending:
        print(f"Prossimo passo: manca il risultato del {pending['played_on']}.")
        print("  python3 calcetto.py week AAAA-MM-GG --result GOL_BIANCA-GOL_SCURA")
    else:
        print("Nessun risultato in sospeso: pronta la prossima settimana.")


def export_all(conn: sqlite3.Connection) -> None:
    os.makedirs(EXPORT_DIR, exist_ok=True)
    ratings = compute_ratings(conn)
    players = load_players(conn)

    def write(name: str, header: list[str], rows: list[list]) -> None:
        with open(os.path.join(EXPORT_DIR, name), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(header)
            w.writerows(rows)

    cls = sorted(
        [p for p in players.values() if p["active"]],
        key=lambda p: -ratings["elo"][p["id"]],
    )
    write(
        "classifica.csv",
        ["nome", "voto", "elo", "ruolo", "partite", "vittorie", "pareggi", "sconfitte"],
        [
            [
                p["name"],
                fmt_vote(ratings["elo"][p["id"]]),
                f"{ratings['elo'][p['id']]:.1f}",
                p["role"],
                ratings["played"][p["id"]],
                ratings["wins"][p["id"]],
                ratings["draws"][p["id"]],
                ratings["losses"][p["id"]],
            ]
            for p in cls
        ],
    )

    partite = []
    for m in conn.execute("SELECT * FROM matches ORDER BY played_on"):
        rows = conn.execute(
            "SELECT player_id, side FROM match_players WHERE match_id = ?", (m["id"],)
        ).fetchall()
        a = [players[r["player_id"]]["name"] for r in rows if r["side"] == "A"]
        b = [players[r["player_id"]]["name"] for r in rows if r["side"] == "B"]
        partite.append(
            [
                m["played_on"],
                ", ".join(a),
                ", ".join(b),
                "" if m["score_a"] is None else m["score_a"],
                "" if m["score_b"] is None else m["score_b"],
            ]
        )
    write(
        "partite.csv",
        ["data", "squadra_bianca", "squadra_scura", "gol_bianca", "gol_scura"],
        partite,
    )

    write(
        "storico_valutazioni.csv",
        ["data", "nome", "voto_prima", "voto_dopo", "delta_elo"],
        [
            [
                h["played_on"],
                players[h["player_id"]]["name"],
                fmt_vote(h["before"]),
                fmt_vote(h["after"]),
                f"{h['delta']:+.1f}",
            ]
            for h in ratings["history"]
        ],
    )


def cmd_export(args) -> None:
    conn = connect()
    export_all(conn)
    print(f"Esportato in {EXPORT_DIR}/ (classifica.csv, partite.csv, storico_valutazioni.csv)")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> None:
    p = argparse.ArgumentParser(
        description="Gestione squadre calcetto: valutazioni Elo, bilanciamento, storico."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("import", help="importa/aggiorna i giocatori da giocatori.csv")
    sp.add_argument("--file")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("add", help="aggiungi o aggiorna un giocatore")
    sp.add_argument("nome")
    sp.add_argument("--voto", type=float, required=True, help="valutazione iniziale 1-10")
    sp.add_argument("--ruolo", default="", help="DIF, CEN o ATT")
    sp.add_argument("--ruolo2", default="", help="ruolo alternativo")
    sp.add_argument("--alias", default="", help="soprannomi separati da virgola")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_add)

    sp = sub.add_parser("week", help="registra il risultato precedente e genera le squadre")
    sp.add_argument("data")
    sp.add_argument("--result", help="risultato precedente (gol Bianca-gol Scura), es. 6-4")
    sp.add_argument("--names", help="file con i 10 nomi (default: settimane/DATA.txt)")
    sp.add_argument("--replace", action="store_true", help="rigenera una partita già esistente")
    sp.set_defaults(func=cmd_week)

    sp = sub.add_parser("result", help="registra o corregge il risultato di una partita")
    sp.add_argument("data")
    sp.add_argument("punteggio", help="gol Bianca-gol Scura, es. 6-4")
    sp.set_defaults(func=cmd_result)

    sp = sub.add_parser("show", help="mostra le squadre di una data")
    sp.add_argument("data")
    sp.add_argument("--gk", action="store_true", help="mostra anche i turni in porta")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("sheet", help="scrive la distinta della partita in formazioni/")
    sp.add_argument("data")
    sp.set_defaults(func=cmd_sheet)

    sp = sub.add_parser("classifica", help="mostra le valutazioni attuali")
    sp.set_defaults(func=cmd_classifica)

    sp = sub.add_parser("stato", help="riepilogo: ultima partita, classifica, cosa manca")
    sp.set_defaults(func=cmd_stato)

    sp = sub.add_parser("export", help="rigenera i CSV in export/")
    sp.set_defaults(func=cmd_export)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
