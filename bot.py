import asyncio
import logging
import random
import sqlite3
import time
from collections import defaultdict
from datetime import datetime

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────── CONFIG ────────────────────────────────────
BOT_TOKEN = "8478408245:AAF7gjxBzBw9FIOdFRi2WU4Oyvdg1l9lNYo"
OWNER_ID = 0  # 8482821204

# Timings (seconds)
JOIN_PHASE_DURATION = 60
NIGHT_PHASE_DURATION = 45
DISCUSSION_DURATION = 90
VOTE_PHASE_DURATION = 60

# Economy
STARTING_COINS = 100
WIN_REWARD = 120
LOSE_REWARD = 50
MVP_REWARD = 30
TRANSFER_TAX = 0.05

# Min players
MIN_PLAYERS = 4

# ─────────────────────────────────── DATABASE ──────────────────────────────────
DB_PATH = "cybermafia.db"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    c = conn.cursor()

    c.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        coins INTEGER DEFAULT 100,
        wins INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        games_played INTEGER DEFAULT 0,
        mvp_count INTEGER DEFAULT 0,
        is_banned INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS games (
        game_id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        status TEXT DEFAULT 'waiting',
        phase TEXT DEFAULT 'join',
        day_number INTEGER DEFAULT 0,
        started_at TEXT,
        ended_at TEXT,
        winner TEXT
    );

    CREATE TABLE IF NOT EXISTS groups (
        chat_id INTEGER PRIMARY KEY,
        chat_title TEXT,
        active_game_id INTEGER DEFAULT NULL,
        total_games INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS inventory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        item_key TEXT,
        quantity INTEGER DEFAULT 1,
        UNIQUE(user_id, item_key)
    );

    CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        from_user INTEGER,
        to_user INTEGER,
        amount INTEGER,
        tax INTEGER,
        type TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS statistics (
        stat_key TEXT PRIMARY KEY,
        stat_value TEXT
    );

    CREATE TABLE IF NOT EXISTS shop (
        item_key TEXT PRIMARY KEY,
        name TEXT,
        price INTEGER,
        description TEXT,
        emoji TEXT
    );

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );

    CREATE TABLE IF NOT EXISTS bank (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        total_coins INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS bans (
        user_id INTEGER PRIMARY KEY,
        reason TEXT,
        banned_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    INSERT OR IGNORE INTO bank (id, total_coins) VALUES (1, 0);

    INSERT OR IGNORE INTO shop VALUES
        ('protection_cert', 'Protection Certificate', 500, 'Protects from one execution.', '🛡️'),
        ('firewall', 'Firewall', 700, 'Blocks one night attack.', '🔥'),
        ('role_scanner', 'Role Scanner', 1200, 'Provides a role hint about another player.', '🔍'),
        ('active_role_crate', 'Active Role Crate', 1500, 'Guaranteed non-citizen role chance.', '📦'),
        ('premium_role_crate', 'Premium Role Crate', 2500, 'Higher chance of rare roles.', '💎');
    """)

    conn.commit()
    conn.close()


def get_user(user_id: int, username: str = None, first_name: str = None):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    if not row:
        c.execute(
            "INSERT INTO users (user_id, username, first_name, coins) VALUES (?, ?, ?, ?)",
            (user_id, username or "", first_name or "Unknown", STARTING_COINS),
        )
        conn.commit()
        c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = c.fetchone()
    conn.close()
    return dict(row)


def update_coins(user_id: int, amount: int):
    conn = get_db()
    conn.execute("UPDATE users SET coins = coins + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()


def add_bank(amount: int):
    conn = get_db()
    conn.execute("UPDATE bank SET total_coins = total_coins + ?", (amount,))
    conn.commit()
    conn.close()


def get_bank():
    conn = get_db()
    row = conn.execute("SELECT total_coins FROM bank WHERE id = 1").fetchone()
    conn.close()
    return row["total_coins"] if row else 0


def get_inventory(user_id: int):
    conn = get_db()
    rows = conn.execute(
        "SELECT item_key, quantity FROM inventory WHERE user_id = ?", (user_id,)
    ).fetchall()
    conn.close()
    return {r["item_key"]: r["quantity"] for r in rows}


def add_item(user_id: int, item_key: str, qty: int = 1):
    conn = get_db()
    conn.execute(
        "INSERT INTO inventory (user_id, item_key, quantity) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id, item_key) DO UPDATE SET quantity = quantity + ?",
        (user_id, item_key, qty, qty),
    )
    conn.commit()
    conn.close()


def remove_item(user_id: int, item_key: str, qty: int = 1) -> bool:
    conn = get_db()
    row = conn.execute(
        "SELECT quantity FROM inventory WHERE user_id = ? AND item_key = ?",
        (user_id, item_key),
    ).fetchone()
    if not row or row["quantity"] < qty:
        conn.close()
        return False
    new_qty = row["quantity"] - qty
    if new_qty <= 0:
        conn.execute(
            "DELETE FROM inventory WHERE user_id = ? AND item_key = ?",
            (user_id, item_key),
        )
    else:
        conn.execute(
            "UPDATE inventory SET quantity = ? WHERE user_id = ? AND item_key = ?",
            (new_qty, user_id, item_key),
        )
    conn.commit()
    conn.close()
    return True


def get_shop_items():
    conn = get_db()
    rows = conn.execute("SELECT * FROM shop").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def log_transaction(from_user, to_user, amount, tax, t_type):
    conn = get_db()
    conn.execute(
        "INSERT INTO transactions (from_user, to_user, amount, tax, type) VALUES (?,?,?,?,?)",
        (from_user, to_user, amount, tax, t_type),
    )
    conn.commit()
    conn.close()


def is_banned(user_id: int) -> bool:
    conn = get_db()
    row = conn.execute("SELECT 1 FROM bans WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row is not None


def ban_user(user_id: int, reason: str = "Admin ban"):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO bans (user_id, reason) VALUES (?, ?)", (user_id, reason)
    )
    conn.execute("UPDATE users SET is_banned = 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def unban_user(user_id: int):
    conn = get_db()
    conn.execute("DELETE FROM bans WHERE user_id = ?", (user_id,))
    conn.execute("UPDATE users SET is_banned = 0 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def get_leaderboard(sort_by="coins", limit=10):
    valid = {"coins", "wins", "games_played", "mvp_count"}
    if sort_by not in valid:
        sort_by = "coins"
    conn = get_db()
    rows = conn.execute(
        f"SELECT user_id, first_name, username, coins, wins, losses, games_played, mvp_count "
        f"FROM users ORDER BY {sort_by} DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_db_stats():
    conn = get_db()
    stats = {}
    stats["total_users"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    stats["total_games"] = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    stats["total_transactions"] = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    stats["total_bans"] = conn.execute("SELECT COUNT(*) FROM bans").fetchone()[0]
    stats["bank_coins"] = get_bank()
    conn.close()
    return stats


# ─────────────────────────────────── GAME STATE ────────────────────────────────
# game_sessions[chat_id] = GameSession
game_sessions: dict = {}


ROLES = {
    "citizen": {"name": "👤 Citizen", "team": "good", "rarity": "common"},
    "hacker": {"name": "💀 Hacker", "team": "mafia", "rarity": "common"},
    "analyst": {"name": "🔎 Analyst", "team": "good", "rarity": "uncommon"},
    "sysadmin": {"name": "🛠️ SysAdmin", "team": "good", "rarity": "uncommon"},
    "zero_day": {"name": "🦠 Zero-Day", "team": "mafia", "rarity": "rare"},
    "vpn": {"name": "🕵️ VPN", "team": "good", "rarity": "rare"},
    "rootkit": {"name": "👾 Rootkit", "team": "mafia", "rarity": "epic"},
    "whistleblower": {"name": "📡 Whistleblower", "team": "good", "rarity": "epic"},
}

NIGHT_MESSAGES = [
    "⚠️ <b>Server breach detected.</b>",
    "🔥 <b>Firewall blocked attack.</b>",
    "💀 <b>User account infected.</b>",
    "🦠 <b>Malware attack detected.</b>",
    "🔐 <b>Unauthorized access attempt logged.</b>",
    "📡 <b>Data exfiltration in progress.</b>",
    "💻 <b>Zero-day exploit executed.</b>",
    "🕵️ <b>Rootkit installed on server.</b>",
]


def assign_roles(player_count: int, use_crates: dict = None) -> list:
    """Return list of role keys based on player count."""
    roles = []
    mafia_count = max(1, player_count // 4)

    # Assign mafia roles
    mafia_roles = ["hacker"] * mafia_count
    if player_count >= 7:
        mafia_roles[-1] = "zero_day"
    if player_count >= 9:
        mafia_roles.append("rootkit")

    roles.extend(mafia_roles)

    # Assign town roles
    remaining = player_count - len(roles)
    town_roles = []
    if player_count >= 5:
        town_roles.append("analyst")
    if player_count >= 6:
        town_roles.append("sysadmin")
    if player_count >= 8:
        town_roles.append("vpn")
    if player_count >= 10:
        town_roles.append("whistleblower")

    roles.extend(town_roles)

    # Fill rest with citizens
    while len(roles) < player_count:
        roles.append("citizen")

    random.shuffle(roles)
    return roles


class GameSession:
    def __init__(self, chat_id: int, creator_id: int):
        self.chat_id = chat_id
        self.creator_id = creator_id
        self.players: dict = {}  # user_id -> player_data
        self.phase = "join"
        self.day_number = 0
        self.night_kills: list = []
        self.votes: dict = {}  # user_id -> voted_for
        self.suspect_id: int = None
        self.execution_votes: dict = {}  # user_id -> 'like' or 'dislike'
        self.night_actions: dict = {}  # user_id -> action_data
        self.game_id: int = None
        self.message_ids: list = []
        self.phase_task = None
        self.vote_message_id = None
        self.started = False
        self.alive_players: set = set()
        self.protected_players: set = set()  # firewall / protection cert users
        self.analyst_checked: set = set()

    def add_player(self, user_id: int, username: str, first_name: str, crates: list = None):
        if user_id in self.players:
            return False
        self.players[user_id] = {
            "user_id": user_id,
            "username": username,
            "first_name": first_name,
            "role": None,
            "alive": True,
            "crates": crates or [],
            "used_protection": False,
            "used_firewall": False,
        }
        self.alive_players.add(user_id)
        return True

    def assign_roles(self):
        role_list = assign_roles(len(self.players))
        for (uid, pdata), role in zip(self.players.items(), role_list):
            pdata["role"] = role

    def get_alive_players(self):
        return {uid: p for uid, p in self.players.items() if p["alive"]}

    def get_mafia_players(self):
        return {uid: p for uid, p in self.players.items() if ROLES[p["role"]]["team"] == "mafia" and p["alive"]}

    def check_win(self):
        alive = self.get_alive_players()
        mafia = self.get_mafia_players()
        town_count = len(alive) - len(mafia)
        if len(mafia) == 0:
            return "town"
        if len(mafia) >= town_count:
            return "mafia"
        return None

    def player_name(self, uid):
        p = self.players.get(uid, {})
        return p.get("first_name", "Unknown")

    def format_player(self, uid):
        p = self.players.get(uid, {})
        fn = p.get("first_name", "Unknown")
        un = p.get("username", "")
        if un:
            return f"<a href='tg://user?id={uid}'>{fn}</a> (@{un})"
        return f"<a href='tg://user?id={uid}'>{fn}</a>"


# ─────────────────────────────────── HELPERS ───────────────────────────────────

async def send_role_dm(context: ContextTypes.DEFAULT_TYPE, session: GameSession, user_id: int):
    p = session.players[user_id]
    role_key = p["role"]
    role_info = ROLES[role_key]
    role_name = role_info["name"]
    team = role_info["team"]

    descriptions = {
        "citizen": "You are a regular user. Work with the town to find the hackers and vote them out!",
        "hacker": "You are part of the hacker syndicate. Eliminate town players each night without getting caught.",
        "analyst": "You are a Security Analyst. Each night you can investigate one player to learn if they are suspicious.",
        "sysadmin": "You are the SysAdmin. Each night you can protect one player from attack.",
        "zero_day": "You are a Zero-Day exploit. Like a Hacker, but also immune to the first investigation.",
        "vpn": "You are the VPN agent. Once per game you can redirect a night action aimed at you to another player.",
        "rootkit": "You are the Rootkit. Each night you can silence one player, preventing them from voting the next day.",
        "whistleblower": "You are the Whistleblower. You know who all the mafia members are from the start!",
    }

    mafia_team = []
    if role_info["team"] == "mafia":
        mafia_team = [
            f"• {session.player_name(uid)} ({ROLES[session.players[uid]['role']]['name']})"
            for uid in session.players
            if ROLES[session.players[uid]["role"]]["team"] == "mafia" and uid != user_id
        ]

    text = (
        f"🖥️ <b>ROLE ASSIGNMENT</b>\n\n"
        f"Your role: {role_name}\n"
        f"Team: {'🔴 Mafia' if team == 'mafia' else '🔵 Town'}\n\n"
        f"📋 {descriptions.get(role_key, '')}"
    )

    if role_key == "whistleblower":
        mafia_list = [
            f"• {session.player_name(uid)} ({ROLES[session.players[uid]['role']]['name']})"
            for uid in session.players
            if ROLES[session.players[uid]["role"]]["team"] == "mafia"
        ]
        text += f"\n\n🚨 <b>Known hackers:</b>\n" + "\n".join(mafia_list)
    elif mafia_team:
        text += f"\n\n🤝 <b>Your syndicate:</b>\n" + "\n".join(mafia_team)

    try:
        await context.bot.send_message(chat_id=user_id, text=text, parse_mode=ParseMode.HTML)
    except Exception:
        pass


async def announce(context, chat_id, text, **kwargs):
    return await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, **kwargs)


# ─────────────────────────────────── GAME FLOW ─────────────────────────────────

async def start_night(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session:
        return

    session.phase = "night"
    session.night_actions = {}
    session.night_kills = []

    text = (
        f"🌑 <b>NIGHT PHASE — Day {session.day_number}</b>\n\n"
        f"{random.choice(NIGHT_MESSAGES)}\n\n"
        f"🔒 The network goes dark. Special operatives, check your DMs for night actions.\n"
        f"⏰ Night ends in {NIGHT_PHASE_DURATION} seconds."
    )
    await announce(context, chat_id, text)

    # Send night action DMs
    for uid, p in session.get_alive_players().items():
        role = p["role"]
        alive_others = [i for i in session.alive_players if i != uid]

        if role == "hacker" or role == "zero_day" or role == "rootkit":
            buttons = [
                [InlineKeyboardButton(
                    f"💀 Attack: {session.player_name(t)}",
                    callback_data=f"night_attack_{chat_id}_{t}"
                )]
                for t in alive_others
                if ROLES[session.players[t]["role"]]["team"] != "mafia"
            ]
            if buttons:
                try:
                    await context.bot.send_message(
                        chat_id=uid,
                        text=f"🌑 <b>Night Action</b>\nChoose a target to attack/infect:",
                        reply_markup=InlineKeyboardMarkup(buttons),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        elif role == "analyst":
            buttons = [
                [InlineKeyboardButton(
                    f"🔍 Scan: {session.player_name(t)}",
                    callback_data=f"night_scan_{chat_id}_{t}"
                )]
                for t in alive_others
            ]
            if buttons:
                try:
                    await context.bot.send_message(
                        chat_id=uid,
                        text=f"🔑 <b>Night Action</b>\nChoose a player to scan:",
                        reply_markup=InlineKeyboardMarkup(buttons),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        elif role == "sysadmin":
            buttons = [
                [InlineKeyboardButton(
                    f"🛡️ Protect: {session.player_name(t)}",
                    callback_data=f"night_protect_{chat_id}_{t}"
                )]
                for t in session.alive_players
            ]
            if buttons:
                try:
                    await context.bot.send_message(
                        chat_id=uid,
                        text=f"🛡️ <b>Night Action</b>\nChoose a player to protect:",
                        reply_markup=InlineKeyboardMarkup(buttons),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

    await asyncio.sleep(NIGHT_PHASE_DURATION)

    if chat_id in game_sessions and game_sessions[chat_id].phase == "night":
        await process_night(context, chat_id)


async def process_night(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session:
        return

    killed = []
    protected = set(session.protected_players)

    # Process mafia attacks
    attack_targets = {}
    for uid, action in session.night_actions.items():
        if action["type"] == "attack":
            target = action["target"]
            attack_targets[target] = uid

    for target_id in attack_targets:
        p = session.players.get(target_id)
        if not p or not p["alive"]:
            continue
        # Check firewall item
        inv = get_inventory(target_id)
        if inv.get("firewall", 0) > 0 and not p.get("used_firewall"):
            remove_item(target_id, "firewall")
            p["used_firewall"] = True
            killed_text = f"🔥 Firewall blocked attack on {session.player_name(target_id)}!"
            session.night_kills.append(("blocked", target_id, killed_text))
            continue
        if target_id in protected:
            session.night_kills.append(("protected", target_id, f"🛡️ {session.player_name(target_id)}'s connection was secured."))
            continue
        p["alive"] = False
        session.alive_players.discard(target_id)
        killed.append(target_id)
        session.night_kills.append(("killed", target_id, f"💀 <b>{session.player_name(target_id)}</b> was taken offline."))

    session.protected_players = set()

    # Build night report
    lines = ["🌅 <b>MORNING REPORT — System Log</b>\n"]
    if not session.night_kills:
        lines.append("✅ No incidents detected. The network is stable.")
    else:
        for kind, uid, msg in session.night_kills:
            if kind in ("killed",):
                role_name = ROLES[session.players[uid]["role"]]["name"]
                lines.append(f"{msg}\n└─ Role revealed: {role_name}")
            else:
                lines.append(msg)

    await announce(context, chat_id, "\n".join(lines))

    winner = session.check_win()
    if winner:
        await end_game(context, chat_id, winner)
        return

    await start_day(context, chat_id)


async def start_day(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session:
        return

    session.phase = "day"
    session.day_number += 1
    session.votes = {}
    session.suspect_id = None
    session.execution_votes = {}

    alive_list = "\n".join(
        f"  {'✅' if p['alive'] else '💀'} {session.player_name(uid)}"
        for uid, p in session.players.items()
    )

    text = (
        f"☀️ <b>DAY PHASE — Day {session.day_number}</b>\n\n"
        f"🧑‍💻 Discuss and identify the hackers among you!\n\n"
        f"<b>Active users ({len(session.alive_players)}):</b>\n{alive_list}\n\n"
        f"⏰ Discussion ends in {DISCUSSION_DURATION} seconds.\n"
        f"Use /vote to nominate a suspect."
    )
    await announce(context, chat_id, text)

    await asyncio.sleep(DISCUSSION_DURATION)

    if chat_id in game_sessions and game_sessions[chat_id].phase == "day":
        await start_voting(context, chat_id)


async def start_voting(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session:
        return

    session.phase = "voting"

    if not session.votes:
        await announce(context, chat_id, "🗳️ No votes cast. The day passes without incident.")
        await start_night(context, chat_id)
        return

    # Tally votes
    tally = defaultdict(int)
    for voter, target in session.votes.items():
        tally[target] += 1

    suspect_id = max(tally, key=lambda x: tally[x])
    session.suspect_id = suspect_id

    vote_counts = "\n".join(
        f"  {session.player_name(uid)}: {cnt} vote(s)"
        for uid, cnt in sorted(tally.items(), key=lambda x: -x[1])
    )

    text = (
        f"⚖️ <b>SUSPECT IDENTIFIED</b>\n\n"
        f"Vote results:\n{vote_counts}\n\n"
        f"🎯 Suspect: <b>{session.player_name(suspect_id)}</b> has been flagged!\n\n"
        f"👍 Like to execute | 👎 Dislike to acquit\n"
        f"⏰ Voting ends in {VOTE_PHASE_DURATION} seconds."
    )

    buttons = [
        [
            InlineKeyboardButton("👍 Execute", callback_data=f"exec_yes_{chat_id}"),
            InlineKeyboardButton("👎 Acquit", callback_data=f"exec_no_{chat_id}"),
        ]
    ]
    msg = await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )
    session.vote_message_id = msg.message_id

    await asyncio.sleep(VOTE_PHASE_DURATION)

    if chat_id in game_sessions and game_sessions[chat_id].phase == "voting":
        await process_execution(context, chat_id)


async def process_execution(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session or not session.suspect_id:
        return

    suspect_id = session.suspect_id
    yes_votes = sum(1 for v in session.execution_votes.values() if v == "yes")
    no_votes = sum(1 for v in session.execution_votes.values() if v == "no")

    # Edit vote message
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=chat_id,
            message_id=session.vote_message_id,
            reply_markup=None,
        )
    except Exception:
        pass

    p = session.players.get(suspect_id)
    if not p:
        return

    if yes_votes > no_votes:
        # Check protection certificate
        inv = get_inventory(suspect_id)
        if inv.get("protection_cert", 0) > 0 and not p.get("used_protection"):
            remove_item(suspect_id, "protection_cert")
            p["used_protection"] = True
            text = (
                f"🛡️ <b>{session.player_name(suspect_id)}</b> used a <b>Protection Certificate</b>!\n"
                f"Account suspension blocked. They live to fight another day."
            )
            await announce(context, chat_id, text)
        else:
            p["alive"] = False
            session.alive_players.discard(suspect_id)
            role_name = ROLES[p["role"]]["name"]
            text = (
                f"🔨 <b>ACCOUNT PERMANENTLY SUSPENDED</b>\n\n"
                f"User <b>{session.player_name(suspect_id)}</b> has been terminated.\n"
                f"└─ Role revealed: {role_name}\n\n"
                f"📊 Vote: 👍 {yes_votes} | 👎 {no_votes}"
            )
            await announce(context, chat_id, text)

            winner = session.check_win()
            if winner:
                await end_game(context, chat_id, winner)
                return
    else:
        text = (
            f"✅ <b>{session.player_name(suspect_id)}</b> was acquitted.\n"
            f"📊 Vote: 👍 {yes_votes} | 👎 {no_votes}"
        )
        await announce(context, chat_id, text)

    session.suspect_id = None
    session.execution_votes = {}
    await start_night(context, chat_id)


async def end_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int, winner: str):
    session = game_sessions.get(chat_id)
    if not session:
        return

    session.phase = "ended"

    if winner == "town":
        win_text = "🏆 <b>TOWN WINS!</b>\nThe hacker syndicate has been neutralized. System integrity restored!"
        win_team = "good"
    else:
        win_text = "💀 <b>HACKERS WIN!</b>\nThe network has been fully compromised. System integrity at 0%!"
        win_team = "mafia"

    # Reveal all roles
    role_reveal = "\n".join(
        f"  {'✅' if p['alive'] else '💀'} {session.player_name(uid)} — {ROLES[p['role']]['name']}"
        for uid, p in session.players.items()
    )

    text = f"{win_text}\n\n<b>Final Role Reveal:</b>\n{role_reveal}"
    await announce(context, chat_id, text)

    # Distribute coins & update stats
    conn = get_db()
    mvp_candidates = []

    for uid, p in session.players.items():
        role = p["role"]
        team = ROLES[role]["team"]
        won = (team == win_team)

        reward = WIN_REWARD if won else LOSE_REWARD
        update_coins(uid, reward)

        if won:
            conn.execute("UPDATE users SET wins = wins + 1 WHERE user_id = ?", (uid,))
        else:
            conn.execute("UPDATE users SET losses = losses + 1 WHERE user_id = ?", (uid,))

        conn.execute("UPDATE users SET games_played = games_played + 1 WHERE user_id = ?", (uid,))
        log_transaction(None, uid, reward, 0, "game_reward")

        if won and p["alive"]:
            mvp_candidates.append(uid)

    # Pick MVP (random among survivors of winning team)
    mvp_id = None
    if mvp_candidates:
        mvp_id = random.choice(mvp_candidates)
        update_coins(mvp_id, MVP_REWARD)
        conn.execute("UPDATE users SET mvp_count = mvp_count + 1 WHERE user_id = ?", (mvp_id,))

    conn.commit()
    conn.close()

    reward_text = (
        f"\n\n💰 <b>Rewards distributed!</b>\n"
        f"  🏆 Winners: +{WIN_REWARD} coins\n"
        f"  😔 Losers: +{LOSE_REWARD} coins"
    )
    if mvp_id:
        reward_text += f"\n  ⭐ MVP: {session.player_name(mvp_id)} +{MVP_REWARD} bonus coins!"

    await announce(context, chat_id, reward_text)

    # Update DB game record
    if session.game_id:
        conn2 = get_db()
        conn2.execute(
            "UPDATE games SET status = 'ended', ended_at = ?, winner = ? WHERE game_id = ?",
            (datetime.utcnow().isoformat(), winner, session.game_id),
        )
        conn2.execute(
            "UPDATE groups SET active_game_id = NULL WHERE chat_id = ?", (chat_id,)
        )
        conn2.commit()
        conn2.close()

    del game_sessions[chat_id]


# ─────────────────────────────────── COMMANDS ──────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    get_user(user.id, user.username, user.first_name)

    text = (
        "🖥️ <b>CyberMafia Bot</b>\n\n"
        "A cyber-themed social deduction game!\n\n"
        "📋 <b>Commands:</b>\n"
        "/newgame — Start a new game\n"
        "/join — Join the current game\n"
        "/startgame — Begin the game\n"
        "/vote — Vote to nominate a suspect\n"
        "/profile — View your profile\n"
        "/balance — Check your coins\n"
        "/shop — Visit the item shop\n"
        "/inventory — View your items\n"
        "/top — Leaderboard\n"
        "/give — Transfer coins\n"
        "/help — Full help\n"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "🖥️ <b>CyberMafia — Help</b>\n\n"
        "<b>Game Commands:</b>\n"
        "/newgame — Create a new game lobby\n"
        "/join — Join the current lobby\n"
        "/startgame — Start the game (creator only)\n"
        "/vote @user — Nominate a suspect\n"
        "/endgame — Force-end game (creator/admin)\n\n"
        "<b>Economy:</b>\n"
        "/profile — Your stats & coins\n"
        "/balance — Quick coin check\n"
        "/shop — Buy items\n"
        "/inventory — Your items\n"
        "/give [amount] — Transfer coins\n\n"
        "<b>Stats:</b>\n"
        "/top — Top 10 leaderboard\n"
        "/stats — Your personal stats\n\n"
        "<b>Roles:</b>\n"
        "👤 Citizen — Find the hackers\n"
        "💀 Hacker — Eliminate town at night\n"
        "🔎 Analyst — Investigate players at night\n"
        "🛠️ SysAdmin — Protect players at night\n"
        "🦠 Zero-Day — Mafia + investigation immunity\n"
        "🕵️ VPN — Can redirect attacks\n"
        "👾 Rootkit — Can silence players\n"
        "📡 Whistleblower — Knows all mafia\n"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_newgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = update.effective_user

    if update.effective_chat.type == "private":
        await update.message.reply_text("❌ Games can only be started in group chats!")
        return

    if is_banned(user.id):
        await update.message.reply_text("❌ You are banned from playing.")
        return

    if chat_id in game_sessions:
        await update.message.reply_text("⚠️ A game is already in progress! Use /endgame to cancel it.")
        return

    get_user(user.id, user.username, user.first_name)

    session = GameSession(chat_id=chat_id, creator_id=user.id)
    game_sessions[chat_id] = session

    # Create DB record
    conn = get_db()
    c = conn.execute(
        "INSERT INTO games (chat_id, status, phase, started_at) VALUES (?, 'waiting', 'join', ?)",
        (chat_id, datetime.utcnow().isoformat()),
    )
    session.game_id = c.lastrowid
    conn.execute(
        "INSERT OR IGNORE INTO groups (chat_id, chat_title) VALUES (?, ?)",
        (chat_id, update.effective_chat.title or ""),
    )
    conn.execute(
        "UPDATE groups SET active_game_id = ?, total_games = total_games + 1 WHERE chat_id = ?",
        (session.game_id, chat_id),
    )
    conn.commit()
    conn.close()

    # Creator joins automatically
    inv = get_inventory(user.id)
    crates = [k for k in inv if "crate" in k for _ in range(inv[k])]
    session.add_player(user.id, user.username or "", user.first_name, crates)

    buttons = [[InlineKeyboardButton("🔌 Join Network", callback_data=f"join_{chat_id}")]]
    text = (
        f"🖥️ <b>CyberMafia — Lobby Created!</b>\n\n"
        f"👤 Players ({len(session.players)}/{MIN_PLAYERS} min):\n"
        f"  • {user.first_name}\n\n"
        f"Press the button below to join!\n"
        f"Game starts in {JOIN_PHASE_DURATION} seconds or when creator uses /startgame."
    )
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)

    # Auto-start after join window
    async def auto_start():
        await asyncio.sleep(JOIN_PHASE_DURATION)
        if chat_id in game_sessions and not game_sessions[chat_id].started:
            if len(game_sessions[chat_id].players) >= MIN_PLAYERS:
                await begin_game(context, chat_id)
            else:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"❌ Not enough players joined (need {MIN_PLAYERS}). Game cancelled.",
                )
                if chat_id in game_sessions:
                    del game_sessions[chat_id]

    asyncio.create_task(auto_start())


async def cmd_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = update.effective_user

    session = game_sessions.get(chat_id)
    if not session:
        await update.message.reply_text("❌ No active game lobby. Use /newgame to start one.")
        return

    if session.started:
        await update.message.reply_text("❌ Game already started.")
        return

    if is_banned(user.id):
        await update.message.reply_text("❌ You are banned from playing.")
        return

    get_user(user.id, user.username, user.first_name)
    inv = get_inventory(user.id)
    crates = [k for k in inv if "crate" in k for _ in range(inv[k])]

    if session.add_player(user.id, user.username or "", user.first_name, crates):
        player_list = "\n".join(f"  • {p['first_name']}" for p in session.players.values())
        await update.message.reply_text(
            f"✅ <b>{user.first_name}</b> joined the network!\n\n"
            f"👥 Players ({len(session.players)}):\n{player_list}",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text("⚠️ You already joined the game!")


async def callback_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data  # join_{chat_id}
    chat_id = int(data.split("_")[1])
    user = query.from_user

    session = game_sessions.get(chat_id)
    if not session or session.started:
        await query.answer("❌ Lobby is no longer active.", show_alert=True)
        return

    if is_banned(user.id):
        await query.answer("❌ You are banned.", show_alert=True)
        return

    get_user(user.id, user.username, user.first_name)
    inv = get_inventory(user.id)
    crates = [k for k in inv if "crate" in k for _ in range(inv[k])]

    if session.add_player(user.id, user.username or "", user.first_name, crates):
        player_list = "\n".join(f"  • {p['first_name']}" for p in session.players.values())
        try:
            await query.edit_message_text(
                f"🖥️ <b>CyberMafia — Lobby</b>\n\n"
                f"👥 Players ({len(session.players)}/{MIN_PLAYERS} min):\n{player_list}\n\n"
                f"Press the button to join!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔌 Join Network", callback_data=f"join_{chat_id}")]]),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        await query.answer(f"✅ Joined as {user.first_name}!")
    else:
        await query.answer("⚠️ You already joined!", show_alert=True)


async def cmd_startgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = update.effective_user

    session = game_sessions.get(chat_id)
    if not session:
        await update.message.reply_text("❌ No active lobby. Use /newgame.")
        return

    if session.creator_id != user.id and user.id != OWNER_ID:
        await update.message.reply_text("❌ Only the game creator can start the game.")
        return

    if len(session.players) < MIN_PLAYERS:
        await update.message.reply_text(f"❌ Need at least {MIN_PLAYERS} players (have {len(session.players)}).")
        return

    await begin_game(context, chat_id)


async def begin_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    session = game_sessions.get(chat_id)
    if not session or session.started:
        return

    session.started = True
    session.assign_roles()
    session.phase = "night"

    player_count = len(session.players)
    text = (
        f"🚀 <b>CYBERMAFIA — GAME STARTING!</b>\n\n"
        f"👥 {player_count} players connected\n"
        f"🔐 Roles have been assigned via DM\n\n"
        f"⚠️ <b>Check your private messages for your role!</b>\n"
        f"If you don't receive a DM, start the bot first: @{(await context.bot.get_me()).username}"
    )
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)

    # Send roles via DM
    for uid in session.players:
        await send_role_dm(context, session, uid)

    await asyncio.sleep(5)
    await start_night(context, chat_id)


async def cmd_vote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = update.effective_user

    session = game_sessions.get(chat_id)
    if not session or session.phase != "day":
        await update.message.reply_text("❌ Voting is only during the day phase.")
        return

    if user.id not in session.alive_players:
        await update.message.reply_text("❌ You are not alive in this game.")
        return

    # Build vote buttons
    alive_others = [uid for uid in session.alive_players if uid != user.id]
    if not alive_others:
        await update.message.reply_text("❌ No valid targets.")
        return

    buttons = [
        [InlineKeyboardButton(
            f"🎯 {session.player_name(uid)}",
            callback_data=f"vote_{chat_id}_{uid}"
        )]
        for uid in alive_others
    ]
    await update.message.reply_text(
        "🗳️ <b>Cast your vote</b>\nWho do you suspect is a hacker?",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def callback_vote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("_")
    chat_id = int(parts[1])
    target_id = int(parts[2])
    user = query.from_user

    session = game_sessions.get(chat_id)
    if not session or session.phase != "day":
        await query.answer("❌ Not in voting phase.", show_alert=True)
        return

    if user.id not in session.alive_players:
        await query.answer("❌ You are not alive.", show_alert=True)
        return

    if user.id in session.votes:
        await query.answer("⚠️ You already voted!", show_alert=True)
        return

    if target_id not in session.alive_players:
        await query.answer("❌ Invalid target.", show_alert=True)
        return

    session.votes[user.id] = target_id
    await query.answer(f"✅ Voted for {session.player_name(target_id)}!")
    await query.edit_message_reply_markup(reply_markup=None)

    total_alive = len(session.alive_players)
    vote_count = len(session.votes)
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"🗳️ <b>{session.player_name(user.id)}</b> cast a vote! ({vote_count}/{total_alive} voted)",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


async def callback_exec(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("_")
    action = parts[1]  # yes or no
    chat_id = int(parts[2])
    user = query.from_user

    session = game_sessions.get(chat_id)
    if not session or session.phase != "voting":
        await query.answer("❌ Not in execution vote phase.", show_alert=True)
        return

    if user.id not in session.alive_players:
        await query.answer("❌ You are not alive.", show_alert=True)
        return

    if user.id in session.execution_votes:
        await query.answer("⚠️ You already voted!", show_alert=True)
        return

    session.execution_votes[user.id] = action
    await query.answer("✅ Vote recorded!")


async def callback_night_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("_")
    # Format: night_{action_type}_{chat_id}_{target_id}
    action_type = parts[1]
    chat_id = int(parts[2])
    target_id = int(parts[3])
    user = query.from_user

    session = game_sessions.get(chat_id)
    if not session or session.phase != "night":
        await query.answer("❌ Not in night phase.", show_alert=True)
        return

    if user.id not in session.alive_players:
        await query.answer("❌ You are not alive.", show_alert=True)
        return

    if user.id in session.night_actions:
        await query.answer("⚠️ You already performed your night action!", show_alert=True)
        return

    if target_id not in session.alive_players:
        await query.answer("❌ Target is no longer active.", show_alert=True)
        return

    session.night_actions[user.id] = {"type": action_type, "target": target_id}

    if action_type == "attack":
        await query.edit_message_text("💀 Attack scheduled. Target will be eliminated at dawn.")
    elif action_type == "scan":
        p = session.players.get(target_id, {})
        role = p.get("role", "unknown")
        team = ROLES.get(role, {}).get("team", "unknown")
        hint = "🔴 SUSPICIOUS — possible threat detected" if team == "mafia" else "🔵 CLEAN — no threats detected"
        await query.edit_message_text(f"🔍 Scan result for {session.player_name(target_id)}:\n{hint}")
    elif action_type == "protect":
        session.protected_players.add(target_id)
        await query.edit_message_text(f"🛡️ Protection deployed for {session.player_name(target_id)}.")

    await query.answer("✅ Action confirmed!")


# ─────────────────────────────────── ECONOMY COMMANDS ──────────────────────────

async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u = get_user(user.id, user.username, user.first_name)
    inv = get_inventory(user.id)

    inv_text = ", ".join(f"{k}×{v}" for k, v in inv.items()) if inv else "Empty"

    text = (
        f"👤 <b>Profile — {u['first_name']}</b>\n"
        f"{'@' + u['username'] if u['username'] else ''}\n\n"
        f"💰 Balance: <b>{u['coins']:,}</b> coins\n"
        f"🏆 Wins: {u['wins']}\n"
        f"💀 Losses: {u['losses']}\n"
        f"🎮 Games: {u['games_played']}\n"
        f"⭐ MVP: {u['mvp_count']}\n\n"
        f"🎒 Inventory: {inv_text}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u = get_user(user.id, user.username, user.first_name)
    await update.message.reply_text(
        f"💰 <b>{user.first_name}</b>, your balance: <b>{u['coins']:,}</b> coins",
        parse_mode=ParseMode.HTML,
    )


async def cmd_shop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    items = get_shop_items()
    lines = ["🛒 <b>CyberMafia Shop</b>\n"]
    buttons = []

    for item in items:
        lines.append(f"{item['emoji']} <b>{item['name']}</b> — {item['price']:,} coins\n   └─ {item['description']}")
        buttons.append([InlineKeyboardButton(
            f"{item['emoji']} Buy {item['name']} ({item['price']:,}¢)",
            callback_data=f"buy_{item['item_key']}"
        )])

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def callback_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    item_key = query.data.split("_", 1)[1]
    user = query.from_user

    conn = get_db()
    item = conn.execute("SELECT * FROM shop WHERE item_key = ?", (item_key,)).fetchone()
    conn.close()

    if not item:
        await query.answer("❌ Item not found.", show_alert=True)
        return

    u = get_user(user.id, user.username, user.first_name)
    price = item["price"]

    if u["coins"] < price:
        await query.answer(f"❌ Insufficient coins! Need {price:,}, have {u['coins']:,}.", show_alert=True)
        return

    update_coins(user.id, -price)
    add_item(user.id, item_key)
    log_transaction(user.id, None, price, 0, "shop_purchase")

    await query.answer(f"✅ Purchased {item['name']}!", show_alert=True)
    try:
        await query.edit_message_reply_markup(reply_markup=query.message.reply_markup)
    except Exception:
        pass

    await context.bot.send_message(
        chat_id=user.id,
        text=f"✅ <b>Purchase successful!</b>\n{item['emoji']} {item['name']} added to your inventory.\nRemaining balance: {u['coins'] - price:,} coins",
        parse_mode=ParseMode.HTML,
    )


async def cmd_inventory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    inv = get_inventory(user.id)
    items = get_shop_items()
    item_map = {i["item_key"]: i for i in items}

    if not inv:
        await update.message.reply_text("🎒 Your inventory is empty. Visit /shop to buy items!")
        return

    lines = ["🎒 <b>Your Inventory</b>\n"]
    for key, qty in inv.items():
        info = item_map.get(key, {})
        emoji = info.get("emoji", "📦")
        name = info.get("name", key)
        lines.append(f"{emoji} {name} × {qty}")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_leaderboard("coins")
    lines = ["🏆 <b>Top 10 Leaderboard</b>\n"]
    medals = ["🥇", "🥈", "🥉"] + ["🔸"] * 7

    for i, r in enumerate(rows):
        name = r["first_name"]
        lines.append(f"{medals[i]} {name} — {r['coins']:,}¢ | {r['wins']}W {r['losses']}L")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u = get_user(user.id, user.username, user.first_name)
    games = u["games_played"]
    winrate = f"{(u['wins'] / games * 100):.1f}%" if games > 0 else "N/A"

    text = (
        f"📊 <b>Stats — {u['first_name']}</b>\n\n"
        f"🎮 Games played: {games}\n"
        f"🏆 Wins: {u['wins']}\n"
        f"💀 Losses: {u['losses']}\n"
        f"📈 Win rate: {winrate}\n"
        f"⭐ MVP awards: {u['mvp_count']}\n"
        f"💰 Total coins: {u['coins']:,}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_give(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    args = context.args

    if not args or not args[0].isdigit():
        await update.message.reply_text("Usage: /give [amount]\nExample: /give 500\n\nThen select a player to send to.")
        return

    amount = int(args[0])
    if amount <= 0:
        await update.message.reply_text("❌ Amount must be positive.")
        return

    u = get_user(user.id, user.username, user.first_name)
    if u["coins"] < amount:
        await update.message.reply_text(f"❌ Insufficient coins. You have {u['coins']:,}.")
        return

    # Get top players as target options (excluding sender)
    conn = get_db()
    rows = conn.execute(
        "SELECT user_id, first_name, username FROM users WHERE user_id != ? AND is_banned = 0 LIMIT 10",
        (user.id,),
    ).fetchall()
    conn.close()

    if not rows:
        await update.message.reply_text("❌ No other players found.")
        return

    tax = int(amount * TRANSFER_TAX)
    receiver_amount = amount - tax

    buttons = [
        [InlineKeyboardButton(
            f"👤 {r['first_name']}",
            callback_data=f"give_{r['user_id']}_{amount}_{user.id}"
        )]
        for r in rows
    ]

    await update.message.reply_text(
        f"💸 <b>Transfer {amount:,} coins</b>\n\n"
        f"Tax: {tax} coins (5%)\n"
        f"Receiver gets: {receiver_amount:,} coins\n\n"
        f"Select recipient:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def callback_give(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("_")
    to_id = int(parts[1])
    amount = int(parts[2])
    from_id = int(parts[3])

    if query.from_user.id != from_id:
        await query.answer("❌ This is not your transfer!", show_alert=True)
        return

    u = get_user(from_id)
    if u["coins"] < amount:
        await query.answer("❌ Insufficient coins!", show_alert=True)
        return

    tax = int(amount * TRANSFER_TAX)
    receiver_amount = amount - tax

    update_coins(from_id, -amount)
    update_coins(to_id, receiver_amount)
    add_bank(tax)
    log_transaction(from_id, to_id, amount, tax, "transfer")

    to_user = get_user(to_id)
    await query.edit_message_text(
        f"✅ <b>Transfer Complete!</b>\n\n"
        f"Sent: {amount:,} coins\n"
        f"Tax: {tax} coins\n"
        f"Received by {to_user['first_name']}: {receiver_amount:,} coins",
        parse_mode=ParseMode.HTML,
    )

    try:
        await context.bot.send_message(
            chat_id=to_id,
            text=f"💰 You received <b>{receiver_amount:,} coins</b> from {u['first_name']}!",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


# ─────────────────────────────────── ADMIN ─────────────────────────────────────

def admin_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_user.id != OWNER_ID:
            await update.message.reply_text("❌ Admin only.")
            return
        return await func(update, context)
    return wrapper


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text("❌ Admin only.")
        return

    stats = get_db_stats()
    bank = get_bank()

    buttons = [
        [InlineKeyboardButton("💰 Give Coins", callback_data="admin_give_coins"),
         InlineKeyboardButton("🔥 Remove Coins", callback_data="admin_remove_coins")],
        [InlineKeyboardButton("🔄 Reset Coins", callback_data="admin_reset_coins"),
         InlineKeyboardButton("🚫 Ban Player", callback_data="admin_ban")],
        [InlineKeyboardButton("✅ Unban Player", callback_data="admin_unban"),
         InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")],
        [InlineKeyboardButton("🎮 Active Games", callback_data="admin_active_games"),
         InlineKeyboardButton("🏦 View Economy", callback_data="admin_economy")],
        [InlineKeyboardButton("📊 DB Stats", callback_data="admin_db_stats"),
         InlineKeyboardButton("🏪 Shop Prices", callback_data="admin_shop")],
        [InlineKeyboardButton("🛑 End Game", callback_data="admin_end_game")],
    ]

    text = (
        f"🔐 <b>Admin Panel</b>\n\n"
        f"👥 Users: {stats['total_users']}\n"
        f"🎮 Games: {stats['total_games']}\n"
        f"💰 Bank: {bank:,} coins\n"
        f"🚫 Bans: {stats['total_bans']}"
    )
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def callback_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.from_user.id != OWNER_ID:
        await query.answer("❌ Admin only.", show_alert=True)
        return

    action = query.data

    if action == "admin_economy":
        conn = get_db()
        total_coins = conn.execute("SELECT SUM(coins) FROM users").fetchone()[0] or 0
        conn.close()
        bank = get_bank()
        text = (
            f"🏦 <b>Economy Overview</b>\n\n"
            f"💰 Total coins in circulation: {total_coins:,}\n"
            f"🏦 Bot bank: {bank:,}\n"
            f"📊 Combined: {total_coins + bank:,}"
        )
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=query.message.reply_markup)

    elif action == "admin_db_stats":
        stats = get_db_stats()
        text = (
            f"📊 <b>Database Statistics</b>\n\n"
            f"👥 Total users: {stats['total_users']}\n"
            f"🎮 Total games: {stats['total_games']}\n"
            f"💸 Transactions: {stats['total_transactions']}\n"
            f"🚫 Banned users: {stats['total_bans']}\n"
            f"🏦 Bank coins: {stats['bank_coins']:,}"
        )
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=query.message.reply_markup)

    elif action == "admin_active_games":
        active = list(game_sessions.keys())
        if active:
            lines = [f"🎮 <b>Active Games ({len(active)})</b>\n"]
            for cid in active:
                s = game_sessions[cid]
                lines.append(f"  Chat {cid}: Phase={s.phase}, Players={len(s.players)}")
        else:
            lines = ["✅ No active games."]
        await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=query.message.reply_markup)

    elif action == "admin_shop":
        items = get_shop_items()
        lines = ["🏪 <b>Shop Prices</b>\n"]
        for item in items:
            lines.append(f"{item['emoji']} {item['name']}: {item['price']:,} coins")
        await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=query.message.reply_markup)

    elif action == "admin_end_game":
        if game_sessions:
            for cid in list(game_sessions.keys()):
                await end_game(context._application, cid, "admin_end")  # type: ignore
            await query.answer("✅ All games ended.", show_alert=True)
        else:
            await query.answer("No active games.", show_alert=True)

    else:
        await query.answer("Feature: use bot commands for this action.", show_alert=True)


async def cmd_admin_give(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Usage: /agive [user_id] [amount]")
        return
    uid, amount = int(args[0]), int(args[1])
    update_coins(uid, amount)
    log_transaction(None, uid, amount, 0, "admin_give")
    await update.message.reply_text(f"✅ Gave {amount:,} coins to user {uid}.")


async def cmd_admin_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Usage: /aremove [user_id] [amount]")
        return
    uid, amount = int(args[0]), int(args[1])
    update_coins(uid, -amount)
    log_transaction(uid, None, amount, 0, "admin_remove")
    await update.message.reply_text(f"✅ Removed {amount:,} coins from user {uid}.")


async def cmd_admin_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if not args:
        await update.message.reply_text("Usage: /areset [user_id]")
        return
    uid = int(args[0])
    conn = get_db()
    conn.execute("UPDATE users SET coins = ? WHERE user_id = ?", (STARTING_COINS, uid))
    conn.commit()
    conn.close()
    await update.message.reply_text(f"✅ Reset coins for user {uid} to {STARTING_COINS}.")


async def cmd_admin_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if not args:
        await update.message.reply_text("Usage: /aban [user_id] [reason]")
        return
    uid = int(args[0])
    reason = " ".join(args[1:]) if len(args) > 1 else "Admin ban"
    ban_user(uid, reason)
    await update.message.reply_text(f"🚫 User {uid} banned. Reason: {reason}")


async def cmd_admin_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if not args:
        await update.message.reply_text("Usage: /aunban [user_id]")
        return
    uid = int(args[0])
    unban_user(uid)
    await update.message.reply_text(f"✅ User {uid} unbanned.")


async def cmd_admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: /abroadcast [message]")
        return
    msg = " ".join(context.args)
    conn = get_db()
    users = conn.execute("SELECT user_id FROM users").fetchall()
    conn.close()
    sent, failed = 0, 0
    for row in users:
        try:
            await context.bot.send_message(
                chat_id=row["user_id"],
                text=f"📢 <b>Broadcast</b>\n\n{msg}",
                parse_mode=ParseMode.HTML,
            )
            sent += 1
        except Exception:
            failed += 1
    await update.message.reply_text(f"✅ Broadcast sent to {sent} users. Failed: {failed}.")


async def cmd_endgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = update.effective_user

    session = game_sessions.get(chat_id)
    if not session:
        await update.message.reply_text("❌ No active game.")
        return

    if session.creator_id != user.id and user.id != OWNER_ID:
        await update.message.reply_text("❌ Only the game creator or admin can end the game.")
        return

    await announce(context, chat_id, "🛑 <b>Game forcefully terminated by admin.</b>")
    if chat_id in game_sessions:
        del game_sessions[chat_id]

    conn = get_db()
    conn.execute("UPDATE groups SET active_game_id = NULL WHERE chat_id = ?", (chat_id,))
    conn.commit()
    conn.close()


# ─────────────────────────────────── MAIN ──────────────────────────────────────

def main():
    init_db()
    logger.info("Database initialized.")

    app = Application.builder().token(BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("newgame", cmd_newgame))
    app.add_handler(CommandHandler("join", cmd_join))
    app.add_handler(CommandHandler("startgame", cmd_startgame))
    app.add_handler(CommandHandler("endgame", cmd_endgame))
    app.add_handler(CommandHandler("vote", cmd_vote))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("shop", cmd_shop))
    app.add_handler(CommandHandler("inventory", cmd_inventory))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("give", cmd_give))
    app.add_handler(CommandHandler("admin", cmd_admin))

    # Admin direct commands
    app.add_handler(CommandHandler("agive", cmd_admin_give))
    app.add_handler(CommandHandler("aremove", cmd_admin_remove))
    app.add_handler(CommandHandler("areset", cmd_admin_reset))
    app.add_handler(CommandHandler("aban", cmd_admin_ban))
    app.add_handler(CommandHandler("aunban", cmd_admin_unban))
    app.add_handler(CommandHandler("abroadcast", cmd_admin_broadcast))

    # Callbacks
    app.add_handler(CallbackQueryHandler(callback_join, pattern=r"^join_"))
    app.add_handler(CallbackQueryHandler(callback_vote, pattern=r"^vote_"))
    app.add_handler(CallbackQueryHandler(callback_exec, pattern=r"^exec_"))
    app.add_handler(CallbackQueryHandler(callback_night_action, pattern=r"^night_"))
    app.add_handler(CallbackQueryHandler(callback_buy, pattern=r"^buy_"))
    app.add_handler(CallbackQueryHandler(callback_give, pattern=r"^give_"))
    app.add_handler(CallbackQueryHandler(callback_admin, pattern=r"^admin_"))

    logger.info("CyberMafia bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()