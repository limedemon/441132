#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Бот "Баттл Голосований" — Telegram Bot API
Один файл, зависимости устанавливаются автоматически.
"""

import os
import sys
import sqlite3
import random
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

# === Автоустановка зависимостей ===
def install_deps():
    try:
        import telegram
    except ImportError:
        os.system(f"{sys.executable} -m pip install python-telegram-bot[ext] -q")
        os.system(f"{sys.executable} -m pip install Pillow -q")

install_deps()

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, InputMediaPhoto
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, ContextTypes, filters
)
from telegram.constants import ParseMode
from PIL import Image, ImageDraw, ImageFont
import io
import threading
import time

# === Логирование ===
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# === Конфиг ===
TOKEN = os.environ.get("BOT_TOKEN", "")
DB_PATH = "battle_bot.db"
BATTLE_DURATION = 600  # 10 минут в секундах
MODERATION_TIMEOUT = 43200  # 12 часов в секундах
CARD_LIMIT = 3
BATTLE_POWER_RANGE = 20  # ±20%
BATTLE_POWER_STEP = 1  # +1% каждую минуту
VOTE_REWARD = 0.02
WIN_REWARD = 1.0
DRAW_REWARD = 0.5
LEADERBOARD_PER_PAGE = 10

# === Состояния ConversationHandler ===
(
    STATE_MENU, STATE_VIEW_CARDS, STATE_CREATE_PHOTO, STATE_CREATE_NAME,
    STATE_CREATE_DESC, STATE_CREATE_PREVIEW, STATE_EDIT_MENU,
    STATE_EDIT_PHOTO, STATE_EDIT_NAME, STATE_EDIT_DESC, STATE_EDIT_PREVIEW,
    STATE_DELETE_CONFIRM, STATE_MOD_APPROVE_POWER, STATE_MOD_REJECT_REASON,
    STATE_ADD_ADMIN, STATE_REMOVE_ADMIN
) = range(16)


# === База данных ===
class Database:
    def __init__(self, path: str):
        self.path = path
        self.init_db()

    def get_conn(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_db(self):
        conn = self.get_conn()
        c = conn.cursor()
        c.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER UNIQUE NOT NULL,
                username TEXT,
                name TEXT,
                gems REAL DEFAULT 0,
                wins INTEGER DEFAULT 0,
                losses INTEGER DEFAULT 0,
                is_admin INTEGER DEFAULT 0,
                is_main_admin INTEGER DEFAULT 0,
                last_battle_time TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                photo_file_id TEXT,
                name TEXT,
                description TEXT,
                power INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                wins INTEGER DEFAULT 0,
                losses INTEGER DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS battles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card1_id INTEGER NOT NULL,
                card2_id INTEGER NOT NULL,
                card1_user_id INTEGER NOT NULL,
                card2_user_id INTEGER NOT NULL,
                card1_votes INTEGER DEFAULT 0,
                card2_votes INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                started_at TEXT DEFAULT (datetime('now')),
                ends_at TEXT,
                group_messages TEXT DEFAULT '{}',
                FOREIGN KEY (card1_id) REFERENCES cards(id),
                FOREIGN KEY (card2_id) REFERENCES cards(id)
            );
            CREATE TABLE IF NOT EXISTS votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                battle_id INTEGER NOT NULL,
                voter_id INTEGER NOT NULL,
                voted_for INTEGER NOT NULL,
                FOREIGN KEY (battle_id) REFERENCES battles(id),
                UNIQUE(battle_id, voter_id)
            );
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER UNIQUE NOT NULL,
                title TEXT,
                added_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS user_cards_pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                photo_file_id TEXT,
                name TEXT,
                description TEXT,
                action TEXT DEFAULT 'create',
                original_card_id INTEGER,
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE INDEX IF NOT EXISTS idx_cards_user ON cards(user_id);
            CREATE INDEX IF NOT EXISTS idx_cards_status ON cards(status);
            CREATE INDEX IF NOT EXISTS idx_battles_status ON battles(status);
            CREATE INDEX IF NOT EXISTS idx_votes_battle ON votes(battle_id);
        """)
        conn.commit()
        conn.close()

    def get_or_create_user(self, telegram_id: int, username: str = None, name: str = None) -> dict:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
        user = c.fetchone()
        if not user:
            # Проверяем, есть ли уже главный админ
            c.execute("SELECT COUNT(*) as cnt FROM users WHERE is_main_admin=1")
            is_main = c.fetchone()['cnt'] == 0
            c.execute(
                "INSERT INTO users (telegram_id, username, name, is_admin, is_main_admin) VALUES (?, ?, ?, ?, ?)",
                (telegram_id, username, name, 1 if is_main else 0, 1 if is_main else 0)
            )
            conn.commit()
            c.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
            user = c.fetchone()
        else:
            if username and user['username'] != username:
                c.execute("UPDATE users SET username=? WHERE telegram_id=?", (username, telegram_id))
                conn.commit()
            if name and user['name'] != name:
                c.execute("UPDATE users SET name=? WHERE telegram_id=?", (name, telegram_id))
                conn.commit()
        result = dict(user)
        conn.close()
        return result

    def get_user_cards(self, user_id: int) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM cards WHERE user_id=? ORDER BY created_at DESC", (user_id,))
        cards = [dict(row) for row in c.fetchall()]
        conn.close()
        return cards

    def get_approved_cards(self, user_id: int) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM cards WHERE user_id=? AND status='approved' ORDER BY created_at DESC", (user_id,))
        cards = [dict(row) for row in c.fetchall()]
        conn.close()
        return cards

    def count_user_cards(self, user_id: int) -> int:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) as cnt FROM cards WHERE user_id=?", (user_id,))
        cnt = c.fetchone()['cnt']
        conn.close()
        return cnt

    def create_card(self, user_id: int, photo_file_id: str, name: str, description: str) -> int:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute(
            "INSERT INTO cards (user_id, photo_file_id, name, description, status) VALUES (?, ?, ?, ?, 'pending')",
            (user_id, photo_file_id, name, description)
        )
        card_id = c.lastrowid
        conn.commit()
        conn.close()
        return card_id

    def update_card(self, card_id: int, **kwargs):
        conn = self.get_conn()
        c = conn.cursor()
        sets = []
        vals = []
        for k, v in kwargs.items():
            sets.append(f"{k}=?")
            vals.append(v)
        vals.append(card_id)
        c.execute(f"UPDATE cards SET {', '.join(sets)} WHERE id=?", vals)
        conn.commit()
        conn.close()

    def delete_card(self, card_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("DELETE FROM cards WHERE id=?", (card_id,))
        conn.commit()
        conn.close()

    def get_card(self, card_id: int) -> Optional[dict]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM cards WHERE id=?", (card_id,))
        card = c.fetchone()
        conn.close()
        return dict(card) if card else None

    def get_pending_cards(self) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM cards WHERE status='pending'")
        cards = [dict(row) for row in c.fetchall()]
        conn.close()
        return cards

    def get_all_admins(self) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE is_admin=1")
        admins = [dict(row) for row in c.fetchall()]
        conn.close()
        return admins

    def get_main_admin(self) -> Optional[dict]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE is_main_admin=1")
        admin = c.fetchone()
        conn.close()
        return dict(admin) if admin else None

    def add_admin(self, telegram_id: int) -> bool:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
        user = c.fetchone()
        if not user:
            conn.close()
            return False
        c.execute("UPDATE users SET is_admin=1 WHERE telegram_id=?", (telegram_id,))
        conn.commit()
        conn.close()
        return True

    def remove_admin(self, telegram_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE users SET is_admin=0, is_main_admin=0 WHERE telegram_id=?", (telegram_id,))
        conn.commit()
        conn.close()

    def get_user_by_tg_id(self, telegram_id: int) -> Optional[dict]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
        user = c.fetchone()
        conn.close()
        return dict(user) if user else None

    def get_user_by_username(self, username: str) -> Optional[dict]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE username=?", (username,))
        user = c.fetchone()
        conn.close()
        return dict(user) if user else None

    def add_group(self, chat_id: int, title: str):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO groups (chat_id, title) VALUES (?, ?)", (chat_id, title))
        conn.commit()
        conn.close()

    def remove_group(self, chat_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("DELETE FROM groups WHERE chat_id=?", (chat_id,))
        conn.commit()
        conn.close()

    def get_all_groups(self) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM groups")
        groups = [dict(row) for row in c.fetchall()]
        conn.close()
        return groups

    def create_battle(self, card1_id: int, card2_id: int, card1_user_id: int, card2_user_id: int) -> int:
        conn = self.get_conn()
        c = conn.cursor()
        ends_at = (datetime.utcnow() + timedelta(seconds=BATTLE_DURATION)).isoformat()
        c.execute(
            "INSERT INTO battles (card1_id, card2_id, card1_user_id, card2_user_id, ends_at) VALUES (?, ?, ?, ?, ?)",
            (card1_id, card2_id, card1_user_id, card2_user_id, ends_at)
        )
        battle_id = c.lastrowid
        conn.commit()
        conn.close()
        return battle_id

    def get_battle(self, battle_id: int) -> Optional[dict]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM battles WHERE id=?", (battle_id,))
        battle = c.fetchone()
        conn.close()
        return dict(battle) if battle else None

    def get_active_battles_for_card(self, card_id: int) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM battles WHERE (card1_id=? OR card2_id=?) AND status='active'", (card_id, card_id))
        battles = [dict(row) for row in c.fetchall()]
        conn.close()
        return battles

    def vote(self, battle_id: int, voter_id: int, voted_for: int) -> bool:
        conn = self.get_conn()
        c = conn.cursor()
        try:
            c.execute("INSERT INTO votes (battle_id, voter_id, voted_for) VALUES (?, ?, ?)",
                      (battle_id, voter_id, voted_for))
            if voted_for == 1:
                c.execute("UPDATE battles SET card1_votes=card1_votes+1 WHERE id=?", (battle_id,))
            else:
                c.execute("UPDATE battles SET card2_votes=card2_votes+1 WHERE id=?", (battle_id,))
            conn.commit()
            conn.close()
            return True
        except sqlite3.IntegrityError:
            conn.close()
            return False

    def get_user_vote(self, battle_id: int, voter_id: int) -> Optional[int]:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT voted_for FROM votes WHERE battle_id=? AND voter_id=?", (battle_id, voter_id))
        row = c.fetchone()
        conn.close()
        return row['voted_for'] if row else None

    def finish_battle(self, battle_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE battles SET status='finished' WHERE id=?", (battle_id,))
        conn.commit()
        conn.close()

    def get_battle_messages(self, battle_id: int) -> dict:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT group_messages FROM battles WHERE id=?", (battle_id,))
        row = c.fetchone()
        conn.close()
        if row and row['group_messages']:
            import json
            return json.loads(row['group_messages'])
        return {}

    def save_battle_message(self, battle_id: int, chat_id: int, message_id: int):
        import json
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT group_messages FROM battles WHERE id=?", (battle_id,))
        row = c.fetchone()
        msgs = json.loads(row['group_messages']) if row and row['group_messages'] else {}
        msgs[str(chat_id)] = message_id
        c.execute("UPDATE battles SET group_messages=? WHERE id=?", (json.dumps(msgs), battle_id))
        conn.commit()
        conn.close()

    def get_active_battles(self) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM battles WHERE status='active'")
        battles = [dict(row) for row in c.fetchall()]
        conn.close()
        return battles

    def update_user_gems(self, user_id: int, gems: float):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE users SET gems=gems+? WHERE id=?", (gems, user_id))
        conn.commit()
        conn.close()

    def add_win(self, user_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE users SET wins=wins+1 WHERE id=?", (user_id,))
        conn.commit()
        conn.close()

    def add_loss(self, user_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE users SET losses=losses+1 WHERE id=?", (user_id,))
        conn.commit()
        conn.close()

    def add_card_win(self, card_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE cards SET wins=wins+1 WHERE id=?", (card_id,))
        conn.commit()
        conn.close()

    def add_card_loss(self, card_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE cards SET losses=losses+1 WHERE id=?", (card_id,))
        conn.commit()
        conn.close()

    def get_leaderboard(self, sort_by: str, offset: int = 0, limit: int = 10) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        if sort_by == 'gems':
            c.execute("SELECT * FROM users ORDER BY gems DESC, wins DESC LIMIT ? OFFSET ?", (limit, offset))
        else:
            c.execute("SELECT * FROM users ORDER BY wins DESC, gems DESC LIMIT ? OFFSET ?", (limit, offset))
        users = [dict(row) for row in c.fetchall()]
        conn.close()
        return users

    def get_leaderboard_total(self) -> int:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) as cnt FROM users")
        cnt = c.fetchone()['cnt']
        conn.close()
        return cnt

    def get_cards_in_battle(self, user_id: int) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("""
            SELECT DISTINCT card_id FROM (
                SELECT card1_id as card_id FROM battles WHERE card1_user_id=? AND status='active'
                UNION
                SELECT card2_id as card_id FROM battles WHERE card2_user_id=? AND status='active'
            )
        """, (user_id, user_id))
        cards = [row['card_id'] for row in c.fetchall()]
        conn.close()
        return cards

    def set_last_battle_time(self, user_id: int):
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("UPDATE users SET last_battle_time=? WHERE id=?",
                  (datetime.utcnow().isoformat(), user_id))
        conn.commit()
        conn.close()

    def get_users_with_cards(self) -> list:
        conn = self.get_conn()
        c = conn.cursor()
        c.execute("""
            SELECT DISTINCT u.* FROM users u
            JOIN cards c ON u.id = c.user_id
            WHERE c.status='approved'
        """)
        users = [dict(row) for row in c.fetchall()]
        conn.close()
        return users


db = Database(DB_PATH)


# === Утилиты ===
def main_menu_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("📋 Карточки", callback_data="cards"),
         InlineKeyboardButton("➕ Создать карту", callback_data="create_card")],
        [InlineKeyboardButton("👤 Профиль", callback_data="profile")]
    ]
    return InlineKeyboardMarkup(buttons)


def main_menu_reply_keyboard(is_admin: bool = False) -> ReplyKeyboardMarkup:
    buttons = [[KeyboardButton("📋 Карточки"), KeyboardButton("➕ Создать карту")],
               [KeyboardButton("👤 Профиль")]]
    if is_admin:
        buttons.append([KeyboardButton("➕ Добавить админа"), KeyboardButton("➖ Удалить админа")])
    return ReplyKeyboardMarkup(buttons, resize_keyboard=True)


def card_text(card: dict) -> str:
    status_emoji = ""
    if card['status'] == 'pending':
        status_emoji = "\n🔰На модерации🔰"
    elif card['status'] == 'rejected':
        status_emoji = "\n❌Отклонена❌"
    elif card['status'] == 'approved':
        status_emoji = ""

    power_text = f" [💥{card['power']}]" if card['status'] == 'approved' else ""
    stats = ""
    if card['status'] == 'approved':
        stats = f"\n🏆{card['wins']}|☠️{card['losses']}"
    elif card['status'] == 'pending':
        stats = "\n🔰На модерации🔰"
    elif card['status'] == 'rejected':
        stats = "\n❌Отклонена❌"

    return (
        f"{card['name']}{power_text}\n"
        f"======================\n"
        f"{card['description']}\n"
        f"======================{stats}"
    )


def format_time_left(seconds: int) -> str:
    m = seconds // 60
    s = seconds % 60
    return f"{m}:{s:02d}"


# === Обработчики ===

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    is_admin = db_user['is_admin'] == 1

    await update.message.reply_text(
        "Добро пожаловать! 🎮\n\n"
        "Бот «Баттл Голосований» — создавай карточки и сражайся с другими игроками!",
        reply_markup=main_menu_reply_keyboard(is_admin)
    )
    return STATE_MENU


async def handle_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    is_admin = db_user['is_admin'] == 1

    if text == "📋 Карточки":
        return await show_cards(update, context)
    elif text == "➕ Создать карту":
        return await start_create_card(update, context)
    elif text == "👤 Профиль":
        return await show_profile(update, context)
    elif text == "➕ Добавить админа" and is_admin:
        await update.message.reply_text(
            "Отправьте ID или @username нового админа:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
        )
        return STATE_ADD_ADMIN
    elif text == "➖ Удалить админа" and is_admin:
        return await show_remove_admin(update, context)
    else:
        await update.message.reply_text(
            "Выберите действие:",
            reply_markup=main_menu_reply_keyboard(is_admin)
        )
        return STATE_MENU


async def show_cards(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    cards = db.get_user_cards(db_user['id'])

    if not cards:
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Создать карту", callback_data="create_card"),
             InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]
        ])
        await update.message.reply_text("У вас пока нет карточек.", reply_markup=keyboard)
        return STATE_MENU

    context.user_data['cards'] = cards
    context.user_data['card_index'] = 0
    return await send_card(update, context, edit=False)


async def send_card(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    cards = context.user_data.get('cards', [])
    idx = context.user_data.get('card_index', 0)

    if not cards:
        await update.callback_query.edit_message_text("Нет карточек.")
        return STATE_MENU

    card = cards[idx]
    total = len(cards)
    text = card_text(card)

    keyboard_buttons = [
        [InlineKeyboardButton("◀️ Назад", callback_data="card_prev"),
         InlineKeyboardButton(f"{idx+1}/{total}", callback_data="card_info"),
         InlineKeyboardButton("Вперёд ▶️", callback_data="card_next")],
        [InlineKeyboardButton("✏️ Изменить", callback_data=f"edit_card_{card['id']}"),
         InlineKeyboardButton("🗑 Удалить", callback_data=f"delete_card_{card['id']}")],
        [InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]
    ]
    keyboard = InlineKeyboardMarkup(keyboard_buttons)

    if card['photo_file_id']:
        try:
            if edit:
                await update.callback_query.edit_message_media(
                    media=InputMediaPhoto(card['photo_file_id'], caption=text),
                    reply_markup=keyboard
                )
            else:
                await update.message.reply_photo(
                    photo=card['photo_file_id'], caption=text, reply_markup=keyboard
                )
        except Exception:
            if edit:
                await update.callback_query.edit_message_text(text, reply_markup=keyboard)
            else:
                await update.message.reply_text(text, reply_markup=keyboard)
    else:
        if edit:
            await update.callback_query.edit_message_text(text, reply_markup=keyboard)
        else:
            await update.message.reply_text(text, reply_markup=keyboard)

    return STATE_VIEW_CARDS


async def card_nav(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    cards = context.user_data.get('cards', [])
    idx = context.user_data.get('card_index', 0)
    total = len(cards)

    if query.data == "card_prev":
        idx = (idx - 1) % total
    elif query.data == "card_next":
        idx = (idx + 1) % total

    context.user_data['card_index'] = idx
    return await send_card(update, context, edit=True)


async def start_create_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    if db.count_user_cards(db_user['id']) >= CARD_LIMIT:
        is_admin = db_user['is_admin'] == 1
        await update.message.reply_text(
            f"Достигнут лимит карт ({CARD_LIMIT}). Удалите одну из существующих.",
            reply_markup=main_menu_reply_keyboard(is_admin)
        )
        return STATE_MENU

    context.user_data['creating_card'] = {}
    await update.message.reply_text(
        "📸 Отправьте фото карточки.\n\n💡 Рекомендуется квадратное фото.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
    )
    return STATE_CREATE_PHOTO


async def create_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        await update.message.reply_text("Пожалуйста, отправьте фото.")
        return STATE_CREATE_PHOTO

    photo = update.message.photo[-1]
    context.user_data['creating_card'] = {'photo_file_id': photo.file_id}

    await update.message.reply_text(
        "✏️ Отправьте название карточки:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
    )
    return STATE_CREATE_NAME


async def create_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['creating_card']['name'] = update.message.text

    await update.message.reply_text(
        "📄 Отправьте описание карточки:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
    )
    return STATE_CREATE_DESC


async def create_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['creating_card']['description'] = update.message.text
    card = context.user_data['creating_card']

    text = (
        f"📋 Превью карточки:\n\n"
        f"{card['name']}\n"
        f"======================\n"
        f"{card['description']}\n"
        f"======================"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Отправить на модерацию", callback_data="submit_card")],
        [InlineKeyboardButton("✏️ Редактировать", callback_data="edit_preview"),
         InlineKeyboardButton("❌ Отмена", callback_data="cancel_action")]
    ])

    if card.get('photo_file_id'):
        await update.message.reply_photo(
            photo=card['photo_file_id'], caption=text, reply_markup=keyboard
        )
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

    return STATE_CREATE_PREVIEW


async def submit_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    card = context.user_data.get('creating_card', {})

    card_id = db.create_card(
        db_user['id'],
        card.get('photo_file_id', ''),
        card.get('name', 'Без названия'),
        card.get('description', 'Без описания')
    )

    # Отправляем на модерацию всем админам
    admins = db.get_all_admins()
    for admin in admins:
        try:
            mod_text = (
                f"📨 Новая карточка на модерацию!\n\n"
                f"От: @{user.username or user.first_name}\n"
                f"Название: {card.get('name', 'Без названия')}\n"
                f"Описание: {card.get('description', 'Без описания')}"
            )
            mod_keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Одобрить", callback_data=f"mod_approve_{card_id}"),
                 InlineKeyboardButton("❌ Отклонить", callback_data=f"mod_reject_{card_id}")],
                [InlineKeyboardButton("🚫 Отмена", callback_data="mod_cancel")]
            ])
            if card.get('photo_file_id'):
                await context.bot.send_photo(
                    chat_id=admin['telegram_id'],
                    photo=card['photo_file_id'],
                    caption=mod_text,
                    reply_markup=mod_keyboard
                )
            else:
                await context.bot.send_message(
                    chat_id=admin['telegram_id'],
                    text=mod_text,
                    reply_markup=mod_keyboard
                )
        except Exception as e:
            logger.error(f"Не удалось отправить модерацию админу {admin['telegram_id']}: {e}")

    await query.edit_message_text("✅ Карточка отправлена на модерацию!")
    context.user_data.pop('creating_card', None)

    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


async def edit_preview(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])

    await query.edit_message_text("Что хотите изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def edit_field_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data

    if data == "edit_field_photo":
        await query.edit_message_text(
            "Отправьте новое фото:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭ Пропустить", callback_data="edit_skip_photo")]])
        )
        return STATE_EDIT_PHOTO
    elif data == "edit_field_name":
        await query.edit_message_text(
            "Отправьте новое название:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭ Пропустить", callback_data="edit_skip_name")]])
        )
        return STATE_EDIT_NAME
    elif data == "edit_field_desc":
        await query.edit_message_text(
            "Отправьте новое описание:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭ Пропустить", callback_data="edit_skip_desc")]])
        )
        return STATE_EDIT_DESC
    elif data == "edit_field_done":
        return await show_edit_preview(update, context)


async def edit_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        await update.message.reply_text("Пожалуйста, отправьте фото.")
        return STATE_EDIT_PHOTO

    photo = update.message.photo[-1]
    if 'creating_card' in context.user_data:
        context.user_data['creating_card']['photo_file_id'] = photo.file_id
    elif 'editing_card' in context.user_data:
        context.user_data['editing_card']['photo_file_id'] = photo.file_id

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])
    await update.message.reply_text("✅ Фото обновлено! Что ещё изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def edit_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if 'creating_card' in context.user_data:
        context.user_data['creating_card']['name'] = update.message.text
    elif 'editing_card' in context.user_data:
        context.user_data['editing_card']['name'] = update.message.text

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])
    await update.message.reply_text("✅ Название обновлено! Что ещё изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def edit_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if 'creating_card' in context.user_data:
        context.user_data['creating_card']['description'] = update.message.text
    elif 'editing_card' in context.user_data:
        context.user_data['editing_card']['description'] = update.message.text

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])
    await update.message.reply_text("✅ Описание обновлено! Что ещё изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def edit_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])
    await query.edit_message_text("Пропущено! Что ещё изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def show_edit_preview(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    card = context.user_data.get('creating_card') or context.user_data.get('editing_card', {})

    text = (
        f"📋 Превью карточки:\n\n"
        f"{card.get('name', 'Без названия')}\n"
        f"======================\n"
        f"{card.get('description', 'Без описания')}\n"
        f"======================"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Отправить на модерацию", callback_data="submit_card")],
        [InlineKeyboardButton("✏️ Редактировать", callback_data="edit_preview"),
         InlineKeyboardButton("❌ Отмена", callback_data="cancel_action")]
    ])

    if card.get('photo_file_id'):
        try:
            await query.edit_message_media(
                media=InputMediaPhoto(card['photo_file_id'], caption=text),
                reply_markup=keyboard
            )
        except Exception:
            await query.edit_message_text(text, reply_markup=keyboard)
    else:
        await query.edit_message_text(text, reply_markup=keyboard)

    return STATE_CREATE_PREVIEW


async def start_edit_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    card = db.get_card(card_id)

    if not card:
        await query.edit_message_text("Карточка не найдена.")
        return STATE_MENU

    context.user_data['editing_card'] = {
        'card_id': card_id,
        'photo_file_id': card['photo_file_id'],
        'name': card['name'],
        'description': card['description']
    }

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🖼 Фото", callback_data="edit_field_photo"),
         InlineKeyboardButton("📝 Название", callback_data="edit_field_name")],
        [InlineKeyboardButton("📄 Описание", callback_data="edit_field_desc"),
         InlineKeyboardButton("✅ Готово", callback_data="edit_field_done")],
        [InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]
    ])

    await query.edit_message_text("Что хотите изменить?", reply_markup=keyboard)
    return STATE_EDIT_MENU


async def submit_edit_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    editing = context.user_data.get('editing_card', {})
    card_id = editing.get('card_id')

    if not card_id:
        await query.edit_message_text("Ошибка: карточка не найдена.")
        return STATE_MENU

    db.update_card(
        card_id,
        photo_file_id=editing.get('photo_file_id', ''),
        name=editing.get('name', 'Без названия'),
        description=editing.get('description', 'Без описания'),
        status='pending'
    )

    user = update.effective_user
    card = db.get_card(card_id)

    admins = db.get_all_admins()
    for admin in admins:
        try:
            mod_text = (
                f"📨 Обновлённая карточка на модерацию!\n\n"
                f"От: @{user.username or user.first_name}\n"
                f"Название: {card['name']}\n"
                f"Описание: {card['description']}"
            )
            mod_keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Одобрить", callback_data=f"mod_approve_{card_id}"),
                 InlineKeyboardButton("❌ Отклонить", callback_data=f"mod_reject_{card_id}")],
                [InlineKeyboardButton("🚫 Отмена", callback_data="mod_cancel")]
            ])
            if card['photo_file_id']:
                await context.bot.send_photo(
                    chat_id=admin['telegram_id'],
                    photo=card['photo_file_id'],
                    caption=mod_text,
                    reply_markup=mod_keyboard
                )
            else:
                await context.bot.send_message(
                    chat_id=admin['telegram_id'],
                    text=mod_text,
                    reply_markup=mod_keyboard
                )
        except Exception as e:
            logger.error(f"Не удалось отправить модерацию админу {admin['telegram_id']}: {e}")

    await query.edit_message_text("✅ Карточка отправлена на повторную модерацию!")
    context.user_data.pop('editing_card', None)

    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


async def delete_card_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    card = db.get_card(card_id)

    if not card:
        await query.edit_message_text("Карточка не найдена.")
        return STATE_MENU

    context.user_data['delete_card_id'] = card_id

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Да, удалить", callback_data=f"delete_yes_{card_id}"),
         InlineKeyboardButton("❌ Нет, отмена", callback_data="delete_no")]
    ])

    await query.edit_message_text(
        f"Вы уверены что хотите удалить карту «{card['name']}»?",
        reply_markup=keyboard
    )
    return STATE_DELETE_CONFIRM


async def delete_card_execute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    db.delete_card(card_id)

    await query.edit_message_text("🗑 Карточка удалена.")

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


async def delete_card_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    cards = context.user_data.get('cards', [])
    idx = context.user_data.get('card_index', 0)

    if cards:
        return await send_card(update, context, edit=True)
    else:
        user = update.effective_user
        db_user = db.get_or_create_user(user.id, user.username, user.first_name)
        await query.edit_message_text("Выберите действие:")
        await context.bot.send_message(
            chat_id=user.id,
            text="Выберите действие:",
            reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
        )
        return STATE_MENU


# === Модерация ===
async def mod_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    context.user_data['mod_card_id'] = card_id

    await query.edit_message_text(
        "Введите силу карты (число):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data=f"mod_approve_cancel_{card_id}")]])
    )
    return STATE_MOD_APPROVE_POWER


async def mod_approve_power(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        power = int(update.message.text)
    except ValueError:
        await update.message.reply_text("Пожалуйста, введите число.")
        return STATE_MOD_APPROVE_POWER

    card_id = context.user_data.get('mod_card_id')
    if not card_id:
        await update.message.reply_text("Ошибка.")
        return STATE_MENU

    card = db.get_card(card_id)
    if not card:
        await update.message.reply_text("Карточка не найдена.")
        return STATE_MENU

    db.update_card(card_id, status='approved', power=power)

    try:
        await context.bot.send_message(
            chat_id=card['user_id'],
            text=f"✅ Ваша карточка «{card['name']}» одобрена! Сила: 💥{power}"
        )
    except Exception:
        pass

    await update.message.reply_text(f"✅ Карточка одобрена с силой 💥{power}")
    return STATE_MENU


async def mod_approve_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    card = db.get_card(card_id)

    if card:
        mod_text = f"Карточка: {card['name']}\nОписание: {card['description']}"
        mod_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Одобрить", callback_data=f"mod_approve_{card_id}"),
             InlineKeyboardButton("❌ Отклонить", callback_data=f"mod_reject_{card_id}")],
            [InlineKeyboardButton("🚫 Отмена", callback_data="mod_cancel")]
        ])
        await query.edit_message_text(mod_text, reply_markup=mod_keyboard)

    return STATE_MENU


async def mod_reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    context.user_data['mod_card_id'] = card_id

    await query.edit_message_text(
        "Напишите причину отклонения:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭ Пропустить", callback_data=f"mod_reject_skip_{card_id}")]])
    )
    return STATE_MOD_REJECT_REASON


async def mod_reject_reason(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reason = update.message.text
    card_id = context.user_data.get('mod_card_id')

    if not card_id:
        await update.message.reply_text("Ошибка.")
        return STATE_MENU

    card = db.get_card(card_id)
    if not card:
        await update.message.reply_text("Карточка не найдена.")
        return STATE_MENU

    db.update_card(card_id, status='rejected')

    try:
        msg = f"❌ Ваша карточка «{card['name']}» отклонена."
        if reason:
            msg += f"\nПричина: {reason}"
        await context.bot.send_message(chat_id=card['user_id'], text=msg)
    except Exception:
        pass

    await update.message.reply_text("❌ Карточка отклонена.")
    return STATE_MENU


async def mod_reject_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    card_id = int(query.data.split('_')[-1])
    card = db.get_card(card_id)

    if not card:
        await query.edit_message_text("Карточка не найдена.")
        return STATE_MENU

    db.update_card(card_id, status='rejected')

    try:
        await context.bot.send_message(
            chat_id=card['user_id'],
            text=f"❌ Ваша карточка «{card['name']}» отклонена."
        )
    except Exception:
        pass

    await query.edit_message_text("❌ Карточка отклонена.")
    return STATE_MENU


async def mod_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("🚫 Модерация отменена.")
    return STATE_MENU


# === Профиль ===
async def show_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    text = (
        f"👤 Профиль • @{db_user['username'] or db_user['name']}\n"
        f"💎 Гемы • {db_user['gems']:.2f}\n"
        f"🏆 Победы • {db_user['wins']}\n"
        f"☠️ Поражения • {db_user['losses']}"
    )

    # Проверяем активный поиск соперника
    if context.user_data.get('searching_battle'):
        text += "\n\n⏳ Поиск соперника..."

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Мои карточки", callback_data="cards")],
        [InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]
    ])

    await update.message.reply_text(text, reply_markup=keyboard)
    return STATE_MENU


# === Админ-панель ===
async def add_admin_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    target_user = None
    if text.startswith('@'):
        username = text[1:]
        target_user = db.get_user_by_username(username)
    else:
        try:
            tg_id = int(text)
            target_user = db.get_user_by_tg_id(tg_id)
        except ValueError:
            pass

    if not target_user:
        await update.message.reply_text("Пользователь не найден. Попробуйте ещё раз.")
        return STATE_ADD_ADMIN

    if target_user['is_admin'] == 1:
        await update.message.reply_text("Этот пользователь уже админ.")
        return STATE_MENU

    db.add_admin(target_user['telegram_id'])
    await update.message.reply_text(f"✅ @{target_user['username'] or target_user['name']} добавлен как админ!")

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    await update.message.reply_text(
        "Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


async def show_remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admins = db.get_all_admins()
    if len(admins) <= 1:
        await update.message.reply_text("Нельзя удалить последнего админа.")
        return STATE_MENU

    buttons = []
    for admin in admins:
        if admin['is_main_admin'] == 1:
            continue
        buttons.append([InlineKeyboardButton(
            f"@{admin['username'] or admin['name']}",
            callback_data=f"remove_admin_{admin['telegram_id']}"
        )])
    buttons.append([InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")])

    await update.message.reply_text(
        "Выберите админа для удаления:",
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    return STATE_REMOVE_ADMIN


async def remove_admin_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    tg_id = int(query.data.split('_')[-1])
    db.remove_admin(tg_id)

    target = db.get_user_by_tg_id(tg_id)
    await query.edit_message_text(f"✅ Админ @{target['username'] or target['name']} удалён.")

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


# === Таблица лидеров ===
async def handle_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.chat.type in ('group', 'supergroup'):
        return

    text = update.message.text.lower().strip()
    if text == 'топ гемы':
        sort_by = 'gems'
        title = "🏆 Топ по гемам"
    elif text == 'топ победы':
        sort_by = 'wins'
        title = "🏆 Топ по победам"
    else:
        return

    context.user_data['leaderboard_sort'] = sort_by
    context.user_data['leaderboard_page'] = 0

    return await send_leaderboard(update, context, title)


async def send_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str = None):
    sort_by = context.user_data.get('leaderboard_sort', 'gems')
    page = context.user_data.get('leaderboard_page', 0)

    if not title:
        title = "🏆 Топ по гемам" if sort_by == 'gems' else "🏆 Топ по победам"

    offset = page * LEADERBOARD_PER_PAGE
    users = db.get_leaderboard(sort_by, offset, LEADERBOARD_PER_PAGE)
    total = db.get_leaderboard_total()
    total_pages = max(1, (total + LEADERBOARD_PER_PAGE - 1) // LEADERBOARD_PER_PAGE)

    if not users:
        text = f"{title}\n\nПока нет игроков."
    else:
        lines = [f"{title}\n"]
        for i, u in enumerate(users):
            rank = offset + i + 1
            name = f"@{u['username']}" if u['username'] else u['name']
            if sort_by == 'gems':
                lines.append(f"{rank}. {name}\n   💎{u['gems']:.2f}")
            else:
                lines.append(f"{rank}. {name}\n   🏆{u['wins']}")
        text = "\n".join(lines)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("◀️ Назад", callback_data="lb_prev"),
         InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="lb_info"),
         InlineKeyboardButton("Вперёд ▶️", callback_data="lb_next")]
    ])

    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

    return STATE_MENU


async def leaderboard_nav(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    page = context.user_data.get('leaderboard_page', 0)
    total = db.get_leaderboard_total()
    total_pages = max(1, (total + LEADERBOARD_PER_PAGE - 1) // LEADERBOARD_PER_PAGE)

    if query.data == "lb_prev":
        page = (page - 1) % total_pages
    elif query.data == "lb_next":
        page = (page + 1) % total_pages

    context.user_data['leaderboard_page'] = page
    return await send_leaderboard(update, context)


# === Бои ===
async def find_opponent(card: dict, all_cards: list) -> Optional[dict]:
    power = card['power']
    range_pct = BATTLE_POWER_RANGE

    for attempt in range(100):
        min_power = int(power * (1 - range_pct / 100))
        max_power = int(power * (1 + range_pct / 100))

        candidates = [
            c for c in all_cards
            if c['id'] != card['id']
            and c['user_id'] != card['user_id']
            and min_power <= c['power'] <= max_power
            and c['status'] == 'approved'
        ]

        if candidates:
            return random.choice(candidates)

        range_pct += BATTLE_POWER_STEP

    return None


async def create_battle_for_user(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    approved_cards = db.get_approved_cards(user_id)
    if not approved_cards:
        return

    cards_in_battle = db.get_cards_in_battle(user_id)
    available_cards = [c for c in approved_cards if c['id'] not in cards_in_battle]
    if not available_cards:
        return

    card = random.choice(available_cards)

    all_users = db.get_users_with_cards()
    all_cards = []
    for u in all_users:
        if u['id'] != user_id:
            user_cards = db.get_approved_cards(u['id'])
            cards_in_b = db.get_cards_in_battle(u['id'])
            available = [c for c in user_cards if c['id'] not in cards_in_b]
            all_cards.extend(available)

    opponent = await find_opponent(card, all_cards)
    if not opponent:
        return

    battle_id = db.create_battle(card['id'], opponent['id'], user_id, opponent['user_id'])

    groups = db.get_all_groups()
    for group in groups:
        try:
            text = format_battle_message(battle_id, card, opponent)
            keyboard = battle_keyboard(battle_id)

            if card['photo_file_id']:
                msg = await context.bot.send_photo(
                    chat_id=group['chat_id'],
                    photo=card['photo_file_id'],
                    caption=text,
                    reply_markup=keyboard
                )
            else:
                msg = await context.bot.send_message(
                    chat_id=group['chat_id'],
                    text=text,
                    reply_markup=keyboard
                )

            db.save_battle_message(battle_id, group['chat_id'], msg.message_id)
        except Exception as e:
            logger.error(f"Ошибка отправки боя в группу {group['chat_id']}: {e}")

    # Запускаем таймер боя
    asyncio.create_task(battle_timer(battle_id, context))


def format_battle_message(battle_id: int, card1: dict, card2: dict) -> str:
    return (
        f"Бой #{battle_id} | ⏱️10:00\n"
        f"======================\n"
        f"👤Игрок 1👤\n"
        f"{card1['name']} [💥{card1['power']}]\n"
        f"{card1['description']}\n"
        f"======================\n"
        f"======================\n"
        f"👥Игрок 2👥\n"
        f"{card2['name']} [💥{card2['power']}]\n"
        f"{card2['description']}\n"
        f"======================"
    )


def battle_keyboard(battle_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Голосовать 👤 👍0", callback_data=f"vote_{battle_id}_1")],
        [InlineKeyboardButton("👥 Голосовать 👥 👍0", callback_data=f"vote_{battle_id}_2")]
    ])


async def battle_timer(battle_id: int, context: ContextTypes.DEFAULT_TYPE):
    start_time = datetime.utcnow()

    while True:
        await asyncio.sleep(25)

        battle = db.get_battle(battle_id)
        if not battle or battle['status'] != 'active':
            break

        elapsed = (datetime.utcnow() - start_time).total_seconds()
        remaining = max(0, BATTLE_DURATION - elapsed)

        if remaining <= 0:
            await finish_battle_action(battle_id, context)
            break

        # Обновляем таймер
        time_str = format_time_left(int(remaining))
        card1 = db.get_card(battle['card1_id'])
        card2 = db.get_card(battle['card2_id'])

        if not card1 or not card2:
            await finish_battle_action(battle_id, context)
            break

        text = (
            f"Бой #{battle_id} | ⏱️{time_str}\n"
            f"======================\n"
            f"👤Игрок 1👤\n"
            f"{card1['name']} [💥{card1['power']}]\n"
            f"{card1['description']}\n"
            f"======================\n"
            f"======================\n"
            f"👥Игрок 2👥\n"
            f"{card2['name']} [💥{card2['power']}]\n"
            f"{card2['description']}\n"
            f"======================"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"👤 Голосовать 👤 👍{battle['card1_votes']}", callback_data=f"vote_{battle_id}_1")],
            [InlineKeyboardButton(f"👥 Голосовать 👥 👍{battle['card2_votes']}", callback_data=f"vote_{battle_id}_2")]
        ])

        messages = db.get_battle_messages(battle_id)
        for chat_id, msg_id in messages.items():
            try:
                await context.bot.edit_message_text(
                    chat_id=int(chat_id),
                    message_id=msg_id,
                    text=text,
                    reply_markup=keyboard
                )
            except Exception:
                pass


async def finish_battle_action(battle_id: int, context: ContextTypes.DEFAULT_TYPE):
    battle = db.get_battle(battle_id)
    if not battle or battle['status'] != 'active':
        return

    db.finish_battle(battle_id)

    card1 = db.get_card(battle['card1_id'])
    card2 = db.get_card(battle['card2_id'])

    if not card1 or not card2:
        return

    v1 = battle['card1_votes']
    v2 = battle['card2_votes']

    if v1 > v2:
        winner_user_id = battle['card1_user_id']
        loser_user_id = battle['card2_user_id']
        winner_card_id = battle['card1_id']
        loser_card_id = battle['card2_id']
    elif v2 > v1:
        winner_user_id = battle['card2_user_id']
        loser_user_id = battle['card1_user_id']
        winner_card_id = battle['card2_id']
        loser_card_id = battle['card1_id']
    else:
        winner_user_id = None
        loser_user_id = None

    if winner_user_id:
        db.update_user_gems(winner_user_id, WIN_REWARD)
        db.add_win(winner_user_id)
        db.add_loss(loser_user_id)
        db.add_card_win(winner_card_id)
        db.add_card_loss(loser_card_id)
    else:
        db.update_user_gems(battle['card1_user_id'], DRAW_REWARD)
        db.update_user_gems(battle['card2_user_id'], DRAW_REWARD)

    # Обновляем сообщения в группах
    result_text = (
        f"Бой #{battle_id} | ❇️Завершен❇️\n"
        f"======================\n"
        f"👤Игрок 1👤\n"
        f"{card1['name']} [💥{card1['power']}]\n"
        f"{card1['description']}\n"
        f"======================\n"
        f"======================\n"
        f"👥Игрок 2👥\n"
        f"{card2['name']} [💥{card2['power']}]\n"
        f"{card2['description']}\n"
        f"======================\n"
        f"Итоги:\n"
        f"👤Игрок 1👤 - 👍{v1}\n"
        f"👥Игрок 2👥 - 👍{v2}"
    )

    messages = db.get_battle_messages(battle_id)
    for chat_id, msg_id in messages.items():
        try:
            await context.bot.edit_message_text(
                chat_id=int(chat_id),
                message_id=msg_id,
                text=result_text
            )
        except Exception:
            pass

    # Уведомления в ЛС
    home_keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]])

    if winner_user_id:
        try:
            await context.bot.send_message(
                chat_id=winner_user_id,
                text=f"🎉 Ваша карточка «{card1['name'] if winner_card_id == battle['card1_id'] else card2['name']}» победила! +1💎",
                reply_markup=home_keyboard
            )
        except Exception:
            pass

        try:
            await context.bot.send_message(
                chat_id=loser_user_id,
                text=f"😔 Ваша карточка проиграла в бою #{battle_id}.",
                reply_markup=home_keyboard
            )
        except Exception:
            pass
    else:
        for uid in [battle['card1_user_id'], battle['card2_user_id']]:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"🤝 Бой #{battle_id} завершился ничьёй! +0.5💎",
                    reply_markup=home_keyboard
                )
            except Exception:
                pass


async def handle_vote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = query.data.split('_')
    battle_id = int(parts[1])
    voted_for = int(parts[2])

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    battle = db.get_battle(battle_id)
    if not battle or battle['status'] != 'active':
        await query.answer("Бой завершён!")
        return

    existing = db.get_user_vote(battle_id, db_user['id'])
    if existing:
        await query.answer("Вы уже голосовали в этом бою!")
        return

    success = db.vote(battle_id, db_user['id'], voted_for)
    if success:
        db.update_user_gems(db_user['id'], VOTE_REWARD)
        await query.answer("✅ Голос учтён! +0.02💎")

        battle = db.get_battle(battle_id)
        card1 = db.get_card(battle['card1_id'])
        card2 = db.get_card(battle['card2_id'])

        remaining = max(0, int((datetime.fromisoformat(battle['ends_at']) - datetime.utcnow()).total_seconds()))
        time_str = format_time_left(remaining) if remaining > 0 else "0:00"

        text = (
            f"Бой #{battle_id} | ⏱️{time_str}\n"
            f"======================\n"
            f"👤Игрок 1👤\n"
            f"{card1['name']} [💥{card1['power']}]\n"
            f"{card1['description']}\n"
            f"======================\n"
            f"======================\n"
            f"👥Игрок 2👥\n"
            f"{card2['name']} [💥{card2['power']}]\n"
            f"{card2['description']}\n"
            f"======================\n"
            f"\nВы проголосовали за {'👤Игрок 1👤' if voted_for == 1 else '👥Игрок 2👥'}"
        )

        try:
            await query.edit_message_text(text)
        except Exception:
            pass


# === Гарантированные бои (каждый час) ===
async def guaranteed_battles(context: ContextTypes.DEFAULT_TYPE):
    users = db.get_users_with_cards()
    for user in users:
        approved_cards = db.get_approved_cards(user['id'])
        if not approved_cards:
            continue

        cards_in_battle = db.get_cards_in_battle(user['id'])
        available = [c for c in approved_cards if c['id'] not in cards_in_battle]
        if not available:
            continue

        await create_battle_for_user(user['id'], context)


# === Отмена ===
async def cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    context.user_data.pop('creating_card', None)
    context.user_data.pop('editing_card', None)
    context.user_data.pop('mod_card_id', None)
    context.user_data.pop('delete_card_id', None)

    await query.edit_message_text("Действие отменено.")
    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


async def main_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    context.user_data.pop('creating_card', None)
    context.user_data.pop('editing_card', None)
    context.user_data.pop('cards', None)
    context.user_data.pop('card_index', None)

    await query.edit_message_text("Выберите действие:")
    await context.bot.send_message(
        chat_id=user.id,
        text="Выберите действие:",
        reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
    )
    return STATE_MENU


# === Групповые события ===
async def new_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for member in update.message.new_chat_members:
        if member.id == context.bot.id:
            db.add_group(update.message.chat_id, update.message.chat.title)
            logger.info(f"Бот добавлен в группу: {update.message.chat.title} ({update.message.chat_id})")


async def left_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.left_chat_member.id == context.bot.id:
        db.remove_group(update.message.chat_id)
        logger.info(f"Бот удалён из группы: {update.message.chat_id}")


# === Обработка текста в группах (таблица лидеров) ===
async def group_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or update.message.chat.type not in ('group', 'supergroup'):
        return

    text = update.message.text.lower().strip()
    if text in ('топ гемы', 'топ победы'):
        await handle_leaderboard(update, context)


# === Обработка текста в ЛС ===
async def private_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or update.message.chat.type != 'private':
        return

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)
    text = update.message.text

    # Проверяем ReplyKeyboard кнопки
    if text == "📋 Карточки":
        return await show_cards(update, context)
    elif text == "➕ Создать карту":
        return await start_create_card(update, context)
    elif text == "👤 Профиль":
        return await show_profile(update, context)
    elif text == "➕ Добавить админа" and db_user['is_admin'] == 1:
        await update.message.reply_text(
            "Отправьте ID или @username нового админа:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
        )
        return STATE_ADD_ADMIN
    elif text == "➖ Удалить админа" and db_user['is_admin'] == 1:
        return await show_remove_admin(update, context)
    else:
        # Если не распознано — главное меню
        await update.message.reply_text(
            "Выберите действие:",
            reply_markup=main_menu_reply_keyboard(db_user['is_admin'] == 1)
        )
        return STATE_MENU


# === Основная функция ===
def main():
    if not TOKEN:
        print("❌ Установите переменную окружения BOT_TOKEN")
        print("   export BOT_TOKEN=your_token_here")
        sys.exit(1)

    app = Application.builder().token(TOKEN).build()

    # ConversationHandler для ЛС
    conv_handler = ConversationHandler(
        entry_points=[
            CommandHandler("start", start),
            MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, private_text_handler),
        ],
        states={
            STATE_MENU: [
                CallbackQueryHandler(show_cards, pattern="^cards$"),
                CallbackQueryHandler(start_create_card_inline, pattern="^create_card$"),
                CallbackQueryHandler(show_profile_inline, pattern="^profile$"),
                CallbackQueryHandler(main_menu_callback, pattern="^main_menu$"),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, handle_menu),
            ],
            STATE_VIEW_CARDS: [
                CallbackQueryHandler(card_nav, pattern="^card_prev$"),
                CallbackQueryHandler(card_nav, pattern="^card_next$"),
                CallbackQueryHandler(card_nav, pattern="^card_info$"),
                CallbackQueryHandler(start_edit_card, pattern="^edit_card_"),
                CallbackQueryHandler(delete_card_confirm, pattern="^delete_card_"),
                CallbackQueryHandler(main_menu_callback, pattern="^main_menu$"),
            ],
            STATE_CREATE_PHOTO: [
                MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, create_photo),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_CREATE_NAME: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, create_name),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_CREATE_DESC: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, create_desc),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_CREATE_PREVIEW: [
                CallbackQueryHandler(submit_card, pattern="^submit_card$"),
                CallbackQueryHandler(edit_preview, pattern="^edit_preview$"),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_EDIT_MENU: [
                CallbackQueryHandler(edit_field_handler, pattern="^edit_field_"),
                CallbackQueryHandler(submit_edit_card, pattern="^submit_card$"),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_EDIT_PHOTO: [
                MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, edit_photo),
                CallbackQueryHandler(edit_skip, pattern="^edit_skip_photo$"),
            ],
            STATE_EDIT_NAME: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, edit_name),
                CallbackQueryHandler(edit_skip, pattern="^edit_skip_name$"),
            ],
            STATE_EDIT_DESC: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, edit_desc),
                CallbackQueryHandler(edit_skip, pattern="^edit_skip_desc$"),
            ],
            STATE_DELETE_CONFIRM: [
                CallbackQueryHandler(delete_card_execute, pattern="^delete_yes_"),
                CallbackQueryHandler(delete_card_cancel, pattern="^delete_no$"),
            ],
            STATE_MOD_APPROVE_POWER: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, mod_approve_power),
                CallbackQueryHandler(mod_approve_cancel, pattern="^mod_approve_cancel_"),
            ],
            STATE_MOD_REJECT_REASON: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, mod_reject_reason),
                CallbackQueryHandler(mod_reject_skip, pattern="^mod_reject_skip_"),
            ],
            STATE_ADD_ADMIN: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, add_admin_handler),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
            STATE_REMOVE_ADMIN: [
                CallbackQueryHandler(remove_admin_handler, pattern="^remove_admin_"),
                CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            ],
        },
        fallbacks=[
            CommandHandler("start", start),
            CallbackQueryHandler(cancel_action, pattern="^cancel_action$"),
            CallbackQueryHandler(main_menu_callback, pattern="^main_menu$"),
        ],
        per_user=True,
        per_chat=True,
    )

    app.add_handler(conv_handler)

    # Модерация (отдельно, т.к. админы могут быть в любом состоянии)
    mod_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(mod_approve, pattern="^mod_approve_"),
            CallbackQueryHandler(mod_reject, pattern="^mod_reject_"),
            CallbackQueryHandler(mod_cancel, pattern="^mod_cancel$"),
        ],
        states={
            STATE_MOD_APPROVE_POWER: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, mod_approve_power),
                CallbackQueryHandler(mod_approve_cancel, pattern="^mod_approve_cancel_"),
            ],
            STATE_MOD_REJECT_REASON: [
                MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, mod_reject_reason),
                CallbackQueryHandler(mod_reject_skip, pattern="^mod_reject_skip_"),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(mod_cancel, pattern="^mod_cancel$"),
        ],
        per_user=True,
        per_chat=True,
    )
    app.add_handler(mod_handler)

    # Голосование
    app.add_handler(CallbackQueryHandler(handle_vote, pattern="^vote_"))

    # Таблица лидеров (навигация)
    app.add_handler(CallbackQueryHandler(leaderboard_nav, pattern="^lb_"))

    # Групповые события
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_chat_member))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, left_chat_member))

    # Текст в группах
    app.add_handler(MessageHandler(filters.TEXT & filters.ChatType.GROUPS, group_text_handler))

    # Гарантированные бои каждый час
    job_queue = app.job_queue
    if job_queue:
        job_queue.run_repeating(
            lambda ctx: asyncio.create_task(guaranteed_battles(ctx)),
            interval=3600,
            first=60
        )

    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)


# === Вспомогательные обработчики для inline кнопок ===
async def start_create_card_inline(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    if db.count_user_cards(db_user['id']) >= CARD_LIMIT:
        await query.edit_message_text(
            f"Достигнут лимит карт ({CARD_LIMIT}). Удалите одну из существующих.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]])
        )
        return STATE_MENU

    context.user_data['creating_card'] = {}
    await query.edit_message_text(
        "📸 Отправьте фото карточки.\n\n💡 Рекомендуется квадратное фото.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Отмена", callback_data="cancel_action")]])
    )
    return STATE_CREATE_PHOTO


async def show_profile_inline(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    db_user = db.get_or_create_user(user.id, user.username, user.first_name)

    text = (
        f"👤 Профиль • @{db_user['username'] or db_user['name']}\n"
        f"💎 Гемы • {db_user['gems']:.2f}\n"
        f"🏆 Победы • {db_user['wins']}\n"
        f"☠️ Поражения • {db_user['losses']}"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Мои карточки", callback_data="cards")],
        [InlineKeyboardButton("🏠 В главное меню", callback_data="main_menu")]
    ])

    await query.edit_message_text(text, reply_markup=keyboard)
    return STATE_MENU


if __name__ == "__main__":
    main()
