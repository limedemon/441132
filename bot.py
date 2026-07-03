import subprocess, sys
subprocess.check_call([sys.executable, "-m", "pip", "install", "aiogram", "aiosqlite"])

import asyncio, logging, os
import aiosqlite
from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

TOKEN = "8956525041:AAF8NnHBMSOUDRbvu1VC6UGmQ54DxbdOcxU"
MAIN_ADMIN = 1018561747
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game.db")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# ======================== DATABASE ========================

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                is_admin INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS currencies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                icon TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rarities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                icon TEXT NOT NULL,
                name TEXT NOT NULL,
                chance INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                photo TEXT,
                hp INTEGER NOT NULL,
                speed REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS units (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                photo TEXT,
                name TEXT NOT NULL,
                rarity_id INTEGER,
                attack_type TEXT NOT NULL,
                damage INTEGER NOT NULL,
                cooldown REAL NOT NULL,
                radius REAL NOT NULL,
                FOREIGN KEY (rarity_id) REFERENCES rarities(id)
            );
            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                map_length INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chapter_currencies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_id INTEGER,
                currency_id INTEGER,
                reward_win INTEGER DEFAULT 0,
                reward_lose INTEGER DEFAULT 0,
                FOREIGN KEY (chapter_id) REFERENCES chapters(id),
                FOREIGN KEY (currency_id) REFERENCES currencies(id)
            );
            CREATE TABLE IF NOT EXISTS waves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_id INTEGER,
                "order" INTEGER NOT NULL,
                FOREIGN KEY (chapter_id) REFERENCES chapters(id)
            );
            CREATE TABLE IF NOT EXISTS wave_mobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave_id INTEGER,
                mob_id INTEGER,
                count INTEGER NOT NULL,
                distance REAL NOT NULL,
                FOREIGN KEY (wave_id) REFERENCES waves(id),
                FOREIGN KEY (mob_id) REFERENCES mobs(id)
            );
            CREATE TABLE IF NOT EXISTS summons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                currency_id INTEGER,
                price INTEGER NOT NULL,
                FOREIGN KEY (currency_id) REFERENCES currencies(id)
            );
            CREATE TABLE IF NOT EXISTS summon_units (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                summon_id INTEGER,
                unit_id INTEGER,
                FOREIGN KEY (summon_id) REFERENCES summons(id),
                FOREIGN KEY (unit_id) REFERENCES units(id)
            );
        """)
        await db.commit()
        # ensure main admin
        await db.execute("INSERT OR IGNORE INTO users (user_id, is_admin) VALUES (?, 1)", (MAIN_ADMIN,))
        await db.commit()

async def ensure_user(user_id, username=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)", (user_id, username))
        await db.commit()

async def is_admin(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT is_admin FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return row and row[0] == 1

async def set_admin(user_id, val=1):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_admin=? WHERE user_id=?", (val, user_id))
        await db.commit()

async def get_all(table, extra=""):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(f"SELECT * FROM {table} {extra}")
        return await cur.fetchall()

async def get_one(table, row_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,))
        return await cur.fetchone()

async def insert(table, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        cols = ", ".join(kwargs.keys())
        phs = ", ".join("?" * len(kwargs))
        await db.execute(f"INSERT INTO {table} ({cols}) VALUES ({phs})", list(kwargs.values()))
        await db.commit()

async def update(table, row_id, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        sets = ", ".join(f"{k}=?" for k in kwargs)
        await db.execute(f"UPDATE {table} SET {sets} WHERE id=?", list(kwargs.values()) + [row_id])
        await db.commit()

async def delete(table, row_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"DELETE FROM {table} WHERE id=?", (row_id,))
        await db.commit()

async def delete_where(table, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        conds = " AND ".join(f"{k}=?" for k in kwargs)
        await db.execute(f"DELETE FROM {table} WHERE {conds}", list(kwargs.values()))
        await db.commit()

async def fetchall_where(table, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        if kwargs:
            conds = " AND ".join(f"{k}=?" for k in kwargs)
            cur = await db.execute(f"SELECT * FROM {table} WHERE {conds}", list(kwargs.values()))
        else:
            cur = await db.execute(f"SELECT * FROM {table}")
        return await cur.fetchall()

# ======================== HELPERS ========================

async def send_menu(message: Message, text, markup=None):
    return await message.answer(text, reply_markup=markup, parse_mode="HTML")

async def delete_and_send(message: Message, text, markup=None):
    try:
        await message.delete()
    except:
        pass
    return await message.answer(text, reply_markup=markup, parse_mode="HTML")

def main_menu_kb(is_admin_user):
    buttons = [
        [KeyboardButton(text="🎮 Играть")],
        [KeyboardButton(text="🎒 Инвентарь")],
        [KeyboardButton(text="🎰 Суммон")],
        [KeyboardButton(text="⚙️ Настройки")],
    ]
    if is_admin_user:
        buttons.append([KeyboardButton(text="🔧 Админ-панель")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def back_kb(text="◀️ Назад"):
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=text)]], resize_keyboard=True)

def admin_main_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="💰 Валюта"), KeyboardButton(text="📖 Главы")],
        [KeyboardButton(text="🗡 Юниты"), KeyboardButton(text="👾 Мобы")],
        [KeyboardButton(text="🔮 Суммон"), KeyboardButton(text="⭐ Редкости")],
        [KeyboardButton(text="◀️ Назад")],
    ], resize_keyboard=True)

def crud_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="➕ Добавить"), KeyboardButton(text="✏️ Изменить")],
        [KeyboardButton(text="🗑 Удалить"), KeyboardButton(text="◀️ Назад")],
    ], resize_keyboard=True)

def skip_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="⏩ Пропустить")],
        [KeyboardButton(text="❌ Отмена")],
    ], resize_keyboard=True)

def cancel_kb():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Отмена")]], resize_keyboard=True)

def list_markup(items, prefix):
    """Inline keyboard from list of (id, label) tuples"""
    buttons = []
    for item in items:
        buttons.append([InlineKeyboardButton(text=item[1], callback_data=f"{prefix}:{item[0]}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def inline_list_with_cancel(items, prefix):
    buttons = []
    for item in items:
        buttons.append([InlineKeyboardButton(text=item[1], callback_data=f"{prefix}:{item[0]}")])
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"{prefix}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def chunked_buttons(items, prefix, chunk_size=8):
    buttons = []
    for i in range(0, len(items), chunk_size):
        row = []
        for item in items[i:i+chunk_size]:
            row.append(InlineKeyboardButton(text=item[1], callback_data=f"{prefix}:{item[0]}"))
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="✅ Готово", callback_data=f"{prefix}:done")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

# ======================== FSM STATES ========================

class CurrencyStates(StatesGroup):
    icon = State()

class RarityStates(StatesGroup):
    icon = State()
    name = State()
    chance = State()

class MobStates(StatesGroup):
    photo = State()
    hp = State()
    speed = State()

class UnitStates(StatesGroup):
    photo = State()
    name = State()
    rarity = State()
    attack_type = State()
    damage = State()
    cooldown = State()
    radius = State()

class SummonStates(StatesGroup):
    name = State()
    currency = State()
    price = State()
    units = State()

class ChapterStates(StatesGroup):
    name = State()
    waves = State()
    map_length = State()
    reward_currencies = State()
    reward_win = State()
    reward_lose = State()

class WaveStates(StatesGroup):
    menu = State()
    add_mobs = State()
    add_count = State()
    add_distance = State()
    edit_select = State()
    edit_rebuild = State()
    delete_select = State()

class EditStates(StatesGroup):
    select = State()
    field = State()

class AddSummonUnits(StatesGroup):
    select = State()

# ======================== /start ========================

@router.message(CommandStart())
async def cmd_start(message: Message):
    await ensure_user(message.from_user.id, message.from_user.username)
    admin = await is_admin(message.from_user.id)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT icon FROM currencies")
        rows = await cur.fetchall()
    if rows:
        currency_lines = "\n".join(f"> {r[0]}" for r in rows)
        text = f"<b>Главное меню</b>\n\n{currency_lines}"
    else:
        text = "<b>Главное меню</b>\n\n<i>Валют пока нет</i>"
    await message.answer(text, reply_markup=main_menu_kb(admin), parse_mode="HTML")

# ======================== MAIN MENU BUTTONS ========================

@router.message(F.text == "🎮 Играть")
@router.message(F.text == "🎒 Инвентарь")
@router.message(F.text == "🎰 Суммон")
@router.message(F.text == "⚙️ Настройки")
async def stub_buttons(message: Message):
    await message.answer("🚧 В разработке", reply_markup=main_menu_kb(await is_admin(message.from_user.id)))

# ======================== ADMIN PANEL ========================

@router.message(F.text == "🔧 Админ-панель")
async def admin_panel(message: Message):
    if not await is_admin(message.from_user.id):
        return await message.answer("⛔ Нет доступа")
    await message.answer("🔧 Админ-панель", reply_markup=admin_main_kb())

@router.message(F.text == "◀️ Назад")
async def go_back(message: Message):
    admin = await is_admin(message.from_user.id)
    await message.answer("Главное меню", reply_markup=main_menu_kb(admin))

# ======================== ADMIN CRUD ROUTER ========================

def detect_entity(text):
    mapping = {
        "💰 Валюта": ("currencies", "валют"),
        "📖 Главы": ("chapters", "глав"),
        "🗡 Юниты": ("units", "юнитов"),
        "👾 Мобы": ("mobs", "мобов"),
        "🔮 Суммон": ("summons", "суммонов"),
        "⭐ Редкости": ("rarities", "редкостей"),
    }
    return mapping.get(text)

@router.message(F.text.in_({"💰 Валюта", "📖 Главы", "🗡 Юниты", "👾 Мобы", "🔮 Суммон", "⭐ Редкости"}))
async def entity_menu(message: Message, state: FSMContext):
    if not await is_admin(message.from_user.id):
        return
    table, label = detect_entity(message.text)
    await state.update_data(entity=table, entity_label=label)
    await message.answer(f"📂 {message.text}", reply_markup=crud_kb())

@router.message(F.text == "➕ Добавить")
async def add_entity(message: Message, state: FSMContext):
    if not await is_admin(message.from_user.id):
        return
    data = await state.get_data()
    entity = data.get("entity")
    if entity == "currencies":
        await state.set_state(CurrencyStates.icon)
        await message.answer("Отправьте иконку валюты (эмодзи):", reply_markup=cancel_kb())
    elif entity == "rarities":
        await state.set_state(RarityStates.icon)
        await message.answer("Отправьте иконку редкости:", reply_markup=cancel_kb())
    elif entity == "mobs":
        await state.set_state(MobStates.photo)
        await message.answer("Отправьте фото моба:", reply_markup=cancel_kb())
    elif entity == "units":
        await state.set_state(UnitStates.photo)
        await message.answer("Отправьте фото юнита:", reply_markup=cancel_kb())
    elif entity == "summons":
        await state.set_state(SummonStates.name)
        await message.answer("Отправьте название суммона:", reply_markup=cancel_kb())
    elif entity == "chapters":
        await state.set_state(ChapterStates.name)
        await message.answer("Отправьте название главы:", reply_markup=cancel_kb())

# ======================== ADD: CURRENCY ========================

@router.message(CurrencyStates.icon)
async def add_currency_icon(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await insert(currencies=table, icon=message.text) if False else None
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO currencies (icon) VALUES (?)", (message.text,))
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Валюта {message.text} добавлена!", reply_markup=crud_kb())

# ======================== ADD: RARITY ========================

@router.message(RarityStates.icon)
async def add_rarity_icon(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await state.update_data(icon=message.text)
    await state.set_state(RarityStates.name)
    await message.answer("Отправьте название редкости:", reply_markup=cancel_kb())

@router.message(RarityStates.name)
async def add_rarity_name(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await state.update_data(name=message.text)
    await state.set_state(RarityStates.chance)
    await message.answer("Отправьте шанс 1 к X (например, 125):", reply_markup=cancel_kb())

@router.message(RarityStates.chance)
async def add_rarity_chance(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO rarities (icon, name, chance) VALUES (?, ?, ?)",
                         (data["icon"], data["name"], int(message.text)))
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Редкость {data['icon']} {data['name']} (1/{message.text}) добавлена!", reply_markup=crud_kb())

# ======================== ADD: MOB ========================

@router.message(MobStates.photo)
async def add_mob_photo(message: Message, state: FSMContext):
    if message.text and message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.photo:
        return await message.answer("❌ Отправьте фото!", reply_markup=cancel_kb())
    await state.update_data(photo=message.photo[-1].file_id)
    await state.set_state(MobStates.hp)
    await message.answer("Отправьте HP моба:", reply_markup=cancel_kb())

@router.message(MobStates.hp)
async def add_mob_hp(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    await state.update_data(hp=int(message.text))
    await state.set_state(MobStates.speed)
    await message.answer("Отправьте скорость моба:", reply_markup=cancel_kb())

@router.message(MobStates.speed)
async def add_mob_speed(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    try:
        speed = float(message.text)
    except ValueError:
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO mobs (photo, hp, speed) VALUES (?, ?, ?)",
                         (data["photo"], data["hp"], speed))
        await db.commit()
    await state.clear()
    await message.answer("✅ Моб добавлен!", reply_markup=crud_kb())

# ======================== ADD: UNIT ========================

@router.message(UnitStates.photo)
async def add_unit_photo(message: Message, state: FSMContext):
    if message.text and message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.photo:
        return await message.answer("❌ Отправьте фото!", reply_markup=cancel_kb())
    await state.update_data(photo=message.photo[-1].file_id)
    await state.set_state(UnitStates.name)
    await message.answer("Отправьте имя юнита:", reply_markup=cancel_kb())

@router.message(UnitStates.name)
async def add_unit_name(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await state.update_data(name=message.text)
    rarities = await get_all("rarities")
    if not rarities:
        await state.clear()
        return await message.answer("❌ Сначала добавьте редкости!", reply_markup=crud_kb())
    items = [(r[0], f"{r[1]} {r[2]} (1/{r[3]})") for r in rarities]
    await state.set_state(UnitStates.rarity)
    await message.answer("Выберите редкость:", reply_markup=inline_list_with_cancel(items, "unit_rarity"))

@router.callback_query(F.data.startswith("unit_rarity:"))
async def unit_rarity_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    if val == "cancel":
        await state.clear()
        await callback.message.edit_text("Отменено")
        await callback.answer()
        return
    await state.update_data(rarity_id=int(val))
    await state.set_state(UnitStates.attack_type)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚔️ Одиночный (1 моб)", callback_data="atk:single")],
        [InlineKeyboardButton(text="💥 AoE (все мобы)", callback_data="atk:aoe")],
        [InlineKeyboardButton(text="🌊 Сплеш (3 моба)", callback_data="atk:splash")],
    ])
    await callback.message.edit_text("Выберите тип атаки:", reply_markup=kb)
    await callback.answer()

@router.callback_query(F.data.startswith("atk:"))
async def unit_attack_cb(callback: CallbackQuery, state: FSMContext):
    atk_type = callback.data.split(":")[1]
    await state.update_data(attack_type=atk_type)
    await state.set_state(UnitStates.damage)
    await callback.message.edit_text("Отправьте урон юнита:")
    await callback.answer()

@router.message(UnitStates.damage)
async def add_unit_damage(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    await state.update_data(damage=int(message.text))
    await state.set_state(UnitStates.cooldown)
    await message.answer("Отправьте КД юнита (до сотых, например 1.5):", reply_markup=cancel_kb())

@router.message(UnitStates.cooldown)
async def add_unit_cooldown(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    try:
        cd = float(message.text)
    except ValueError:
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    await state.update_data(cooldown=cd)
    await state.set_state(UnitStates.radius)
    await message.answer("Отправьте радиус юнита:", reply_markup=cancel_kb())

@router.message(UnitStates.radius)
async def add_unit_radius(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    try:
        radius = float(message.text)
    except ValueError:
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO units (photo, name, rarity_id, attack_type, damage, cooldown, radius) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (data["photo"], data["name"], data["rarity_id"], data["attack_type"],
             data["damage"], data["cooldown"], radius))
        await db.commit()
    await state.clear()
    await message.answer("✅ Юнит добавлен!", reply_markup=crud_kb())

# ======================== ADD: SUMMON ========================

@router.message(SummonStates.name)
async def add_summon_name(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await state.update_data(name=message.text)
    currencies = await get_all("currencies")
    if not currencies:
        await state.clear()
        return await message.answer("❌ Сначала добавьте валюты!", reply_markup=crud_kb())
    items = [(c[0], c[1]) for c in currencies]
    await state.set_state(SummonStates.currency)
    await message.answer("Выберите валюту для открытия суммона:", reply_markup=inline_list_with_cancel(items, "sum_cur"))

@router.callback_query(F.data.startswith("sum_cur:"))
async def summon_currency_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    if val == "cancel":
        await state.clear()
        await callback.message.edit_text("Отменено")
        await callback.answer()
        return
    await state.update_data(currency_id=int(val))
    await state.set_state(SummonStates.price)
    await callback.message.edit_text("Отправьте цену суммона:")
    await callback.answer()

@router.message(SummonStates.price)
async def add_summon_price(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    await state.update_data(price=int(message.text))
    units = await get_all("units")
    if not units:
        await state.clear()
        return await message.answer("❌ Сначала добавьте юнитов!", reply_markup=crud_kb())
    items = [(u[0], u[2]) for u in units]
    await state.set_state(SummonStates.units)
    await state.update_data(selected_units=[], all_units=items)
    await message.answer("Выберите юнитов для суммона (нажимайте на кнопки):", reply_markup=chunked_buttons(items, "sum_unit"))

@router.callback_query(F.data.startswith("sum_unit:"))
async def summon_unit_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    data = await state.get_data()
    selected = data.get("selected_units", [])
    if val == "done":
        if not selected:
            return await callback.answer("Выберите хотя бы 1 юнита!", show_alert=True)
        name = data["name"]
        currency_id = data["currency_id"]
        price = data["price"]
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT INTO summons (name, currency_id, price) VALUES (?, ?, ?)",
                             (name, currency_id, price))
            await db.commit()
            cur = await db.execute("SELECT last_insert_rowid()")
            summon_id = (await cur.fetchone())[0]
            for uid in selected:
                await db.execute("INSERT INTO summon_units (summon_id, unit_id) VALUES (?, ?)",
                                 (summon_id, uid))
            await db.commit()
        await state.clear()
        await callback.message.edit_text(f"✅ Суммон '{name}' добавлен!")
        await callback.answer()
        return
    uid = int(val)
    if uid in selected:
        selected.remove(uid)
    else:
        selected.append(uid)
    await state.update_data(selected_units=selected)
    all_units = data.get("all_units", [])
    # rebuild buttons with checkmarks
    buttons = []
    for u in all_units:
        mark = "✅" if u[0] in selected else ""
        buttons.append([InlineKeyboardButton(text=f"{mark}{u[1]}", callback_data=f"sum_unit:{u[0]}")])
    buttons.append([InlineKeyboardButton(text="✅ Готово", callback_data="sum_unit:done")])
    await callback.message.edit_reply_markup(inline_keyboard=buttons)
    await callback.answer()

# ======================== ADD: CHAPTER ========================

@router.message(ChapterStates.name)
async def add_chapter_name(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    await state.update_data(name=message.text, waves_data=[])
    await state.set_state(ChapterStates.waves)
    await message.answer(
        "🌊 <b>Меню волн</b>\n\nДобавьте, измените или удалите волны, затем нажмите Далее.",
        reply_markup=ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="➕ Добавить волну")],
            [KeyboardButton(text="✏️ Изменить волну"), KeyboardButton(text="🗑 Удалить волну")],
            [KeyboardButton(text="✅ Далее"), KeyboardButton(text="❌ Отмена")],
        ], resize_keyboard=True), parse_mode="HTML")

@router.message(ChapterStates.waves, F.text == "➕ Добавить волну")
async def wave_add_start(message: Message, state: FSMContext):
    mobs = await get_all("mobs")
    if not mobs:
        return await message.answer("❌ Сначала добавьте мобов!")
    items = [(m[0], f"Моб #{m[0]} (HP:{m[2]} SPD:{m[3]})") for m in mobs]
    await state.update_data(wave_mobs_selected=[], wave_mobs_count={}, all_mobs=items)
    await state.set_state(WaveStates.add_mobs)
    await message.answer("Выберите мобов для волны:", reply_markup=chunked_buttons(items, "wmob"))

@router.callback_query(F.data.startswith("wmob:"), WaveStates.add_mobs)
async def wave_mob_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    data = await state.get_data()
    selected = data.get("wave_mobs_selected", [])
    if val == "done":
        if not selected:
            return await callback.answer("Выберите хотя бы 1 моба!", show_alert=True)
        await state.set_state(WaveStates.add_count)
        await state.update_data(wave_mob_idx=0)
        await callback.message.edit_text("Укажите количество для каждого моба:")
        await callback.answer()
        mob_id = selected[0]
        all_mobs = data.get("all_mobs", [])
        mob_label = next((m[1] for m in all_mobs if m[0] == mob_id), f"Моб #{mob_id}")
        await callback.message.answer(f"Сколько мобов '{mob_label}' будет в волне?", reply_markup=cancel_kb())
        return
    mid = int(val)
    if mid in selected:
        selected.remove(mid)
    else:
        selected.append(mid)
    await state.update_data(wave_mobs_selected=selected)
    all_mobs = data.get("all_mobs", [])
    buttons = []
    for m in all_mobs:
        mark = "✅" if m[0] in selected else ""
        buttons.append([InlineKeyboardButton(text=f"{mark}{m[1]}", callback_data=f"wmob:{m[0]}")])
    buttons.append([InlineKeyboardButton(text="✅ Готово", callback_data="wmob:done")])
    await callback.message.edit_reply_markup(inline_keyboard=buttons)
    await callback.answer()

@router.message(WaveStates.add_count)
async def wave_count(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    selected = data["wave_mobs_selected"]
    idx = data["wave_mob_idx"]
    counts = data.get("wave_mobs_count", {})
    counts[selected[idx]] = int(message.text)
    idx += 1
    if idx < len(selected):
        await state.update_data(wave_mob_idx=idx, wave_mobs_count=counts)
        all_mobs = data.get("all_mobs", [])
        mob_id = selected[idx]
        mob_label = next((m[1] for m in all_mobs if m[0] == mob_id), f"Моб #{mob_id}")
        await message.answer(f"Сколько мобов '{mob_label}' будет в волне?", reply_markup=cancel_kb())
    else:
        await state.update_data(wave_mobs_count=counts, wave_mob_idx=0)
        await state.set_state(WaveStates.add_distance)
        await message.answer("Отправьте расстояние между мобами:", reply_markup=cancel_kb())

@router.message(WaveStates.add_distance)
async def wave_distance(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    try:
        dist = float(message.text)
    except ValueError:
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    wave_info = {
        "mobs": data["wave_mobs_count"],
        "distance": dist,
    }
    waves_data = data.get("waves_data", [])
    # Check if we're rebuilding an existing wave
    edit_idx = data.get("edit_wave_idx")
    if edit_idx is not None and 0 <= edit_idx < len(waves_data):
        waves_data[edit_idx] = wave_info
        msg = f"✅ Волна #{edit_idx+1} обновлена!"
    else:
        waves_data.append(wave_info)
        msg = f"✅ Волна #{len(waves_data)} добавлена!"
    await state.update_data(waves_data=waves_data, edit_wave_idx=None)
    await state.set_state(ChapterStates.waves)
    await message.answer(
        f"{msg}\n\n🌊 <b>Меню волн</b>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="➕ Добавить волну")],
            [KeyboardButton(text="✏️ Изменить волну"), KeyboardButton(text="🗑 Удалить волну")],
            [KeyboardButton(text="✅ Далее"), KeyboardButton(text="❌ Отмена")],
        ], resize_keyboard=True), parse_mode="HTML")

@router.message(ChapterStates.waves, F.text == "✏️ Изменить волну")
async def wave_edit_start(message: Message, state: FSMContext):
    data = await state.get_data()
    waves_data = data.get("waves_data", [])
    if not waves_data:
        return await message.answer("❌ Волн пока нет!")
    items = [(str(i), f"Волна #{i+1} ({len(w['mobs'])} мобов)") for i, w in enumerate(waves_data)]
    await state.set_state(WaveStates.edit_select)
    await message.answer("Выберите волну для изменения:", reply_markup=inline_list_with_cancel(items, "wedit"))

@router.callback_query(F.data.startswith("wedit:"))
async def wave_edit_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    if val == "cancel":
        await state.set_state(ChapterStates.waves)
        await callback.message.edit_text("Отменено")
        await callback.answer()
        return
    idx = int(val)
    await state.update_data(edit_wave_idx=idx)
    mobs = await get_all("mobs")
    if not mobs:
        await callback.answer("Нет мобов!", show_alert=True)
        return
    items = [(m[0], f"Моб #{m[0]} (HP:{m[2]} SPD:{m[3]})") for m in mobs]
    await state.set_state(WaveStates.edit_rebuild)
    await state.update_data(wave_mobs_selected=[], wave_mobs_count={}, all_mobs=items, wave_mob_idx=0)
    await callback.message.edit_text("Пересоберите волну. Выберите мобов:")
    await callback.answer()
    await callback.message.answer("Выберите мобов:", reply_markup=chunked_buttons(items, "wreb"))

@router.callback_query(F.data.startswith("wreb:"), WaveStates.edit_rebuild)
async def wave_rebuild_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    data = await state.get_data()
    selected = data.get("wave_mobs_selected", [])
    if val == "done":
        if not selected:
            return await callback.answer("Выберите мобов!", show_alert=True)
        await state.set_state(WaveStates.add_count)
        await state.update_data(wave_mob_idx=0, _rebuilding=True)
        all_mobs = data.get("all_mobs", [])
        mob_id = selected[0]
        mob_label = next((m[1] for m in all_mobs if m[0] == mob_id), f"Моб #{mob_id}")
        await callback.message.edit_text("Укажите количество для каждого моба:")
        await callback.message.answer(f"Сколько '{mob_label}'?", reply_markup=cancel_kb())
        await callback.answer()
        return
    mid = int(val)
    if mid in selected:
        selected.remove(mid)
    else:
        selected.append(mid)
    await state.update_data(wave_mobs_selected=selected)
    all_mobs = data.get("all_mobs", [])
    buttons = []
    for m in all_mobs:
        mark = "✅" if m[0] in selected else ""
        buttons.append([InlineKeyboardButton(text=f"{mark}{m[1]}", callback_data=f"wreb:{m[0]}")])
    buttons.append([InlineKeyboardButton(text="✅ Готово", callback_data="wreb:done")])
    await callback.message.edit_reply_markup(inline_keyboard=buttons)
    await callback.answer()

@router.message(ChapterStates.waves, F.text == "✅ Далее")
async def wave_done(message: Message, state: FSMContext):
    await state.set_state(ChapterStates.map_length)
    await message.answer("Отправьте длину карты:", reply_markup=cancel_kb())

@router.message(ChapterStates.map_length)
async def chapter_map_length(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    await state.update_data(map_length=int(message.text))
    currencies = await get_all("currencies")
    if not currencies:
        await state.clear()
        return await message.answer("❌ Сначала добавьте валюты!", reply_markup=crud_kb())
    items = [(c[0], c[1]) for c in currencies]
    await state.set_state(ChapterStates.reward_currencies)
    await state.update_data(selected_currencies=[])
    await message.answer("Выберите валюты для награды:", reply_markup=chunked_buttons(items, "rch"))

@router.callback_query(F.data.startswith("rch:"))
async def chapter_reward_currency_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    data = await state.get_data()
    selected = data.get("selected_currencies", [])
    if val == "done":
        if not selected:
            return await callback.answer("Выберите валюты!", show_alert=True)
        await state.update_data(reward_currencies_idx=0, reward_win={}, reward_lose={})
        await state.set_state(ChapterStates.reward_win)
        cur_id = selected[0]
        cur = await get_one("currencies", cur_id)
        await callback.message.edit_text("Укажите награду за победу для каждой валюты:")
        await callback.message.answer(f"Отправьте сумму за победу для {cur[1]}:", reply_markup=cancel_kb())
        await callback.answer()
        return
    cid = int(val)
    if cid in selected:
        selected.remove(cid)
    else:
        selected.append(cid)
    await state.update_data(selected_currencies=selected)
    currencies = await get_all("currencies")
    buttons = []
    for c in currencies:
        mark = "✅" if c[0] in selected else ""
        buttons.append([InlineKeyboardButton(text=f"{mark}{c[1]}", callback_data=f"rch:{c[0]}")])
    buttons.append([InlineKeyboardButton(text="✅ Готово", callback_data="rch:done")])
    await callback.message.edit_reply_markup(inline_keyboard=buttons)
    await callback.answer()

@router.message(ChapterStates.reward_win)
async def chapter_reward_win(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    selected = data["selected_currencies"]
    idx = data["reward_currencies_idx"]
    reward_win = data.get("reward_win", {})
    reward_win[selected[idx]] = int(message.text)
    idx += 1
    if idx < len(selected):
        await state.update_data(reward_currencies_idx=idx, reward_win=reward_win)
        cur = await get_one("currencies", selected[idx])
        await message.answer(f"Отправьте сумму за победу для {cur[1]}:", reply_markup=cancel_kb())
    else:
        await state.update_data(reward_win=reward_win, reward_currencies_idx=0)
        await state.set_state(ChapterStates.reward_lose)
        cur = await get_one("currencies", selected[0])
        await message.answer(f"Отправьте сумму за поражение для {cur[1]}:", reply_markup=cancel_kb())

@router.message(ChapterStates.reward_lose)
async def chapter_reward_lose(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    if not message.text.isdigit():
        return await message.answer("❌ Отправьте число!", reply_markup=cancel_kb())
    data = await state.get_data()
    selected = data["selected_currencies"]
    idx = data["reward_currencies_idx"]
    reward_lose = data.get("reward_lose", {})
    reward_lose[selected[idx]] = int(message.text)
    idx += 1
    if idx < len(selected):
        await state.update_data(reward_currencies_idx=idx, reward_lose=reward_lose)
        cur = await get_one("currencies", selected[idx])
        await message.answer(f"Отправьте сумму за поражение для {cur[1]}:", reply_markup=cancel_kb())
    else:
        # Save chapter
        name = data["name"]
        map_length = data["map_length"]
        waves_data = data.get("waves_data", [])
        reward_win = data.get("reward_win", {})
        reward_lose = data.get("reward_lose", {})

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT INTO chapters (name, map_length) VALUES (?, ?)", (name, map_length))
            await db.commit()
            cur = await db.execute("SELECT last_insert_rowid()")
            chapter_id = (await cur.fetchone())[0]

            for i, wave in enumerate(waves_data):
                await db.execute("INSERT INTO waves (chapter_id, \"order\") VALUES (?, ?)", (chapter_id, i + 1))
                await db.commit()
                wcur = await db.execute("SELECT last_insert_rowid()")
                wave_id = (await wcur.fetchone())[0]
                for mob_id, count in wave["mobs"].items():
                    await db.execute(
                        "INSERT INTO wave_mobs (wave_id, mob_id, count, distance) VALUES (?, ?, ?, ?)",
                        (wave_id, mob_id, count, wave["distance"]))
                await db.commit()

            for cur_id in selected:
                await db.execute(
                    "INSERT INTO chapter_currencies (chapter_id, currency_id, reward_win, reward_lose) VALUES (?, ?, ?, ?)",
                    (chapter_id, cur_id, reward_win.get(cur_id, 0), reward_lose.get(cur_id, 0)))
            await db.commit()

        await state.clear()
        await message.answer(f"✅ Глава '{name}' добавлена! ({len(waves_data)} волн)", reply_markup=crud_kb())

# ======================== CANCEL HANDLER ========================

@router.message(F.text == "❌ Отмена")
async def cancel_handler(message: Message, state: FSMContext):
    current = await state.get_state()
    if current is None:
        return
    await state.clear()
    await message.answer("Отменено", reply_markup=admin_main_kb())

# ======================== DELETE / EDIT ========================

@router.message(F.text == "🗑 Удалить")
async def delete_entity(message: Message, state: FSMContext):
    if not await is_admin(message.from_user.id):
        return
    data = await state.get_data()
    entity = data.get("entity")
    if not entity:
        return
    items = await get_all(entity)
    if not items:
        return await message.answer("❌ Список пуст!")
    if entity == "currencies":
        labels = [(i[0], i[1]) for i in items]
    elif entity == "rarities":
        labels = [(i[0], f"{i[1]} {i[2]}") for i in items]
    elif entity == "mobs":
        labels = [(i[0], f"Моб #{i[0]} (HP:{i[2]})") for i in items]
    elif entity == "units":
        labels = [(i[0], i[2]) for i in items]
    elif entity == "summons":
        labels = [(i[0], i[1]) for i in items]
    elif entity == "chapters":
        labels = [(i[0], i[1]) for i in items]
    else:
        labels = [(i[0], str(i[0])) for i in items]
    await state.set_state(EditStates.select)
    await state.update_data(edit_mode="delete")
    await message.answer("Выберите для удаления:", reply_markup=inline_list_with_cancel(labels, "del"))

@router.callback_query(F.data.startswith("del:"))
async def delete_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    if val == "cancel":
        await state.set_state(None)
        await callback.message.edit_text("Отменено")
        await callback.answer()
        return
    rid = int(val)
    data = await state.get_data()
    entity = data.get("entity")
    await delete(entity, rid)
    await state.set_state(None)
    await callback.message.edit_text(f"✅ Удалено!")
    await callback.answer()

@router.message(F.text == "✏️ Изменить")
async def edit_entity(message: Message, state: FSMContext):
    if not await is_admin(message.from_user.id):
        return
    data = await state.get_data()
    entity = data.get("entity")
    if not entity:
        return
    items = await get_all(entity)
    if not items:
        return await message.answer("❌ Список пуст!")
    if entity == "currencies":
        labels = [(i[0], i[1]) for i in items]
    elif entity == "rarities":
        labels = [(i[0], f"{i[1]} {i[2]}") for i in items]
    elif entity == "mobs":
        labels = [(i[0], f"Моб #{i[0]} (HP:{i[2]})") for i in items]
    elif entity == "units":
        labels = [(i[0], i[2]) for i in items]
    elif entity == "summons":
        labels = [(i[0], i[1]) for i in items]
    elif entity == "chapters":
        labels = [(i[0], i[1]) for i in items]
    else:
        labels = [(i[0], str(i[0])) for i in items]
    await state.set_state(EditStates.select)
    await state.update_data(edit_mode="edit")
    await message.answer("Выберите для изменения:", reply_markup=inline_list_with_cancel(labels, "edit"))

@router.callback_query(F.data.startswith("edit:"))
async def edit_cb(callback: CallbackQuery, state: FSMContext):
    val = callback.data.split(":")[1]
    if val == "cancel":
        await state.set_state(None)
        await callback.message.edit_text("Отменено")
        await callback.answer()
        return
    rid = int(val)
    data = await state.get_data()
    entity = data.get("entity")
    await state.update_data(edit_id=rid)
    # Show current values and ask what to change
    row = await get_one(entity, rid)
    if not row:
        await callback.message.edit_text("❌ Не найдено")
        await callback.answer()
        return
    text = f"Текущие данные: {row}\nОтправьте новое значение или нажмите Пропустить"
    await state.set_state(EditStates.field)
    await callback.message.edit_text(f"Редактирование #{rid}")
    await callback.message.answer(text, reply_markup=skip_kb())
    await callback.answer()

@router.message(EditStates.field)
async def edit_field(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        return await message.answer("Отменено", reply_markup=admin_main_kb())
    data = await state.get_data()
    entity = data.get("entity")
    rid = data.get("edit_id")
    if message.text == "⏩ Пропустить":
        await state.clear()
        return await message.answer("Пропущено", reply_markup=crud_kb())
    # Generic update - update the name/icon field
    row = await get_one(entity, rid)
    if entity == "currencies":
        await update("currencies", rid, icon=message.text)
    elif entity == "rarities":
        # Simple: just ask for new name
        await update("rarities", rid, name=message.text)
    elif entity == "mobs":
        if message.text.isdigit():
            await update("mobs", rid, hp=int(message.text))
    elif entity == "units":
        await update("units", rid, name=message.text)
    elif entity == "summons":
        await update("summons", rid, name=message.text)
    elif entity == "chapters":
        await update("chapters", rid, name=message.text)
    await state.clear()
    await message.answer(f"✅ #{rid} обновлено!", reply_markup=crud_kb())

# ======================== MAIN ========================

async def main():
    await init_db()
    print("Бот запущен!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
