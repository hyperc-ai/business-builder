from __future__ import annotations

from typing import Any

LANGS = ("en", "es", "ru")
NAMES = {"en": "English", "es": "Español", "ru": "Русский"}


def lang_of(value: Any) -> str:
    """'es-MX' → 'es', 'ru_RU' → 'ru', anything unknown → 'en'."""
    s = str(value or "").strip().lower().replace("_", "-")
    for part in s.split(","):
        code = part.split(";")[0].strip().split("-")[0]
        if code in LANGS:
            return code
    return "en"


def current_lang() -> str:
    """The member's language: their choice (``bot.lang``), else what the page detected (``bot.lang_detected``, from navigator.languages via X-HCB-Lang), else English."""
    try:
        from . import store
        return lang_of(store.setting("bot.lang") or store.setting("bot.lang_detected") or "en")
    except Exception:
        return "en"


def tz_name() -> str:
    try:
        from . import store
        return store.setting("bot.tz") or "UTC"
    except Exception:
        return "UTC"


WEEKDAYS = {"en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
            "es": ("lun", "mar", "mié", "jue", "vie", "sáb", "dom"),
            "ru": ("пн", "вт", "ср", "чт", "пт", "сб", "вс")}


def when(ts: float | None, lang: str | None = None, *, now: float | None = None) -> str:
    import datetime as dt
    import time as _time
    if not ts:
        return ""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz_name())
    except Exception:
        zone = dt.timezone.utc
    code = lang_of(lang) if lang else current_lang()
    t_ = dt.datetime.fromtimestamp(float(ts), zone)
    n_ = dt.datetime.fromtimestamp(float(now if now is not None else _time.time()), zone)
    if t_.date() == n_.date():
        return t_.strftime("%H:%M")
    if 0 < (t_.date() - n_.date()).days < 7:
        return f"{WEEKDAYS[code][t_.weekday()]} {t_.strftime('%H:%M')}"
    return t_.strftime("%Y-%m-%d %H:%M")


def quiet_hours(now: float | None = None, start: int = 22, end: int = 8) -> bool:
    import datetime as dt
    import time as _time
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz_name())
    except Exception:
        zone = dt.timezone.utc
    h = dt.datetime.fromtimestamp(float(now if now is not None else _time.time()), zone).hour
    return h >= start or h < end


def t(table: dict, key: str, lang: str | None = None, **kw: Any) -> str:
    entry = table.get(key)
    if entry is None:
        return key
    if isinstance(entry, str):
        text = entry
    else:
        code = lang_of(lang) if lang else current_lang()
        text = entry.get(code) or entry.get("en") or key
    if kw:
        try:
            return text.format(**kw)
        except (KeyError, IndexError, ValueError):
            return text
    return text


WORDS = {
    "bot_name": {"en": "HyperC Bot", "es": "HyperC Bot", "ru": "HyperC Bot"},
    "main_purpose": {
        "en": "Your business assistant: e-mail, research, leads, follow-ups and Business Builder.",
        "es": "Tu asistente de negocios: correo, investigación, clientes potenciales, seguimientos y Business Builder.",
        "ru": "Ваш бизнес-ассистент: почта, исследования, лиды, напоминания и Business Builder.",
    },
    "paced": {
        "en": "Paused by your plan's pace until {when} — I'll pick this up then.",
        "es": "En pausa por el ritmo de tu plan hasta las {when}; lo retomo entonces.",
        "ru": "Пауза по лимиту тарифа до {when} — продолжу тогда.",
    },
    "paced_soon": {
        "en": "Paused by your plan's pace for a few minutes — I'll pick this up by itself.",
        "es": "En pausa unos minutos por el ritmo de tu plan; lo retomo solo.",
        "ru": "Небольшая пауза по лимиту тарифа — продолжу сам.",
    },
    "no_plan": {
        "en": "Your account has no bot plan yet — pick one to start: {url}",
        "es": "Tu cuenta aún no tiene un plan del bot; elige uno para empezar: {url}",
        "ru": "У аккаунта пока нет тарифа бота — выберите тариф: {url}",
    },
    "upgrade_line": {
        "en": "More room: upgrade to {plan} — {url}",
        "es": "Más capacidad: pasa a {plan} — {url}",
        "ru": "Нужно больше? Перейдите на {plan} — {url}",
    },
    "error_turn": {
        "en": "Something went wrong on my side — I'll try again shortly.",
        "es": "Algo falló de mi lado; lo intento de nuevo en breve.",
        "ru": "У меня что-то сломалось — скоро попробую снова.",
    },
    "budget": {
        "en": "Your HyperC balance is used up — top it up and I'll continue.",
        "es": "Tu saldo de HyperC se agotó; recárgalo y continúo.",
        "ru": "Баланс HyperC закончился — пополните, и я продолжу.",
    },
    "secret_refused": {
        "en": "Please don't paste passwords here — use the secure form below. It goes straight to your vault.",
        "es": "No pegues contraseñas aquí; usa el formulario seguro de abajo. Va directo a tu bóveda.",
        "ru": "Не вставляйте пароли в чат — используйте защищённую форму ниже. Она сохраняет их прямо в хранилище.",
    },
    "new_while_working": {
        "en": "(new message while you were working)",
        "es": "(new message while you were working)",
        "ru": "(new message while you were working)",
    },
}


ENGINE_WORDS = {
    "shell_instead": {
        "en": "{engine} can't run right now ({why}) — my browser uses the built-in one for now.",
        "es": "{engine} no puede funcionar ahora ({why}); mi navegador usa el integrado por ahora.",
        "ru": "{engine} сейчас не запускается ({why}) — пока мой браузер работает на встроенном.",
    },
    "engine_chrome": {"en": "Chrome", "es": "Chrome", "ru": "Chrome"},
    "engine_chromium": {"en": "Chromium", "es": "Chromium", "ru": "Chromium"},
    "engine_cdp": {"en": "The external browser", "es": "El navegador externo", "ru": "Внешний браузер"},
    "engine_shell": {"en": "The built-in browser", "es": "El navegador integrado", "ru": "Встроенный браузер"},
    "why_memory": {"en": "your plan has less than 3 GB of memory", "es": "tu plan tiene menos de 3 GB de memoria",
                   "ru": "в вашем тарифе меньше 3 ГБ памяти"},
    "why_hold": {"en": "the workspace is short of memory right now",
                 "es": "al espacio de trabajo le falta memoria ahora mismo",
                 "ru": "рабочему пространству сейчас не хватает памяти"},
    "why_probe": {"en": "it does not start on this workspace", "es": "no arranca en este espacio de trabajo",
                  "ru": "он не запускается в этом рабочем пространстве"},
    "why_failed": {"en": "it failed to start a moment ago", "es": "no arrancó hace un momento",
                   "ru": "он только что не смог запуститься"},
    "why_off": {"en": "it is switched off on this workspace", "es": "está desactivado en este espacio de trabajo",
                "ru": "он отключён в этом рабочем пространстве"},
    "why_absent": {"en": "it is not installed on this workspace", "es": "no está instalado en este espacio de trabajo",
                   "ru": "он не установлен в этом рабочем пространстве"},
    "why_cdp": {"en": "no external browser address is set", "es": "no hay dirección de navegador externo",
                "ru": "адрес внешнего браузера не задан"},
    "gate_refused": {
        "en": "Google refused a sign-in in my browser (“this browser or app may not be secure”). I can retry. For "
              "Gmail, connecting it — {url} — or an SMTP login in Settings is also available.",
        "es": "Google no permitió iniciar sesión desde mi navegador («este navegador o aplicación puede no ser "
              "seguro»). Para Gmail, conéctalo en su lugar — {url} — o dame un acceso SMTP en Ajustes.",
        "ru": "Google не дал войти из моего браузера («этот браузер или приложение могут быть небезопасными»). Для "
              "Gmail подключите его напрямую — {url} — или дайте мне вход SMTP в настройках.",
    },
}


DEEP_WORDS = {
    "codex_no_plan": {
        "en": "Deep mode comes with Bot Pro and the bigger plans.",
        "es": "El modo profundo viene con Bot Pro y los planes mayores.",
        "ru": "Глубокий режим входит в Bot Pro и старшие тарифы.",
    },
    "codex_no_jail": {
        "en": "Deep mode needs a sandbox (bubblewrap) that doesn't start on this computer, so it stays off.",
        "es": "El modo profundo necesita un entorno aislado (bubblewrap) que no arranca en este equipo, así que "
              "sigue desactivado.",
        "ru": "Глубокому режиму нужна песочница (bubblewrap), а она не запускается на этом компьютере, поэтому он "
              "выключен.",
    },
    "codex_missing": {
        "en": "Deep mode needs the Codex program, which is missing here — reinstall the app.",
        "es": "El modo profundo necesita el programa Codex, que falta aquí; reinstala la aplicación.",
        "ru": "Глубокому режиму нужна программа Codex, а её здесь нет — переустановите приложение.",
    },
    "codex_no_exec": {
        "en": "Deep mode can't start the Codex program inside its sandbox on this computer, so it stays off.",
        "es": "El modo profundo no puede iniciar el programa Codex dentro de su entorno aislado en este equipo, así "
              "que sigue desactivado.",
        "ru": "Глубокий режим не может запустить программу Codex в своей песочнице на этом компьютере, поэтому он "
              "выключен.",
    },
    "codex_no_browser": {
        "en": "My browser didn't start in deep mode this time, so I'm working without it for now.",
        "es": "Mi navegador no arrancó en el modo profundo esta vez, así que de momento trabajo sin él.",
        "ru": "Мой браузер в этот раз не запустился в глубоком режиме, поэтому пока работаю без него.",
    },
    "codex_no_llm": {
        "en": "Deep mode needs the AI connection (your P34 key or your own DeepSeek key), which isn't set up.",
        "es": "El modo profundo necesita la conexión de IA (tu clave P34 o tu propia clave de DeepSeek), que no "
              "está configurada.",
        "ru": "Глубокому режиму нужно подключение к ИИ (ключ P34 или свой ключ DeepSeek), а оно не настроено.",
    },
    "codex_no_reply": {
        "en": "Done — nothing more to add.",
        "es": "Listo; nada más que añadir.",
        "ru": "Готово — добавить нечего.",
    },
    "bad_engine": {
        "en": "The engine is quick or deep.",
        "es": "El motor es rápido o profundo.",
        "ru": "Режим: быстрый или глубокий.",
    },
}
