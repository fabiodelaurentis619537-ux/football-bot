import asyncio
import os
import uvicorn
import requests
from contextlib import asynccontextmanager
from fastapi import FastAPI
from telethon import TelegramClient, events
from telethon.errors import AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError
from telethon.sessions import StringSession
from parser import parse_football_signal

API_ID = int(os.getenv("TELEGRAM_API_ID", "32460540"))
API_HASH = os.getenv("TELEGRAM_API_HASH", "6264fe26dc85fdc4bca5bcf051af54e1")
SESSION_STRING = os.getenv("TELEGRAM_SESSION", "").strip()

ALTERVISTA_URL = os.getenv("ALTERVISTA_URL", "https://meteocerignola.altervista.org/PROGRAVITA/RICEVI.php")

# Opzionale: nome/username del canale o bot sorgente (vuoto = accetta da tutte le chat)
TARGET_CHAT = os.getenv("TARGET_CHAT", "").strip()

# Attesa iniziale per evitare sovrapposizione IP durante i deploy su Render
STARTUP_DELAY_SEC = int(os.getenv("STARTUP_DELAY_SEC", "20"))

client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH) if SESSION_STRING else None
last_status = "starting"


def register_handlers(tg_client: TelegramClient):
    @tg_client.on(events.NewMessage)
    async def handler(event):
        text = event.raw_text or ""
        if not text:
            return

        try:
            chat = await event.get_chat()
            chat_title = getattr(chat, "title", "") or ""
            chat_username = getattr(chat, "username", "") or ""
            chat_first = getattr(chat, "first_name", "") or ""
            chat_name = chat_title or chat_username or chat_first or "Chat"
        except Exception:
            chat_title = chat_username = chat_first = ""
            chat_name = "Chat"

        # Filtro opzionale per canale/bot specifico se TARGET_CHAT è impostato su Render
        if TARGET_CHAT:
            target_low = TARGET_CHAT.lstrip("@").lower()
            haystack = f"{chat_title} {chat_username} {chat_first}".lower()
            if target_low not in haystack:
                return

        # Accetta QUALSIASI segnale match (senza bloccare nessun filtro)
        is_match = (
            "Live Match Alert" in text
            or "Dangerous Attacks" in text
            or ("🆚" in text and "⏱" in text)
        )
        if not is_match:
            return

        parsed = parse_football_signal(text)
        filtro_nome = parsed.get("filter") or "SENZA_FILTRO"
        print(f"[!] SEGNALE RILEVATO [{filtro_nome}] da [{chat_name}]", flush=True)

        try:
            res = await asyncio.to_thread(
                requests.post, ALTERVISTA_URL, json=parsed, timeout=10
            )
            print(f"[+] Inviato ad Altervista: {res.status_code} - {res.text}", flush=True)
        except Exception as e:
            print(f"[-] Errore invio ad Altervista: {e}", flush=True)


async def start_telegram():
    global last_status
    if not client:
        last_status = "missing_session"
        print("[!] ERRORE: variabile d'ambiente TELEGRAM_SESSION non impostata su Render!", flush=True)
        return

    register_handlers(client)

    print(f"[*] Attesa di sicurezza ({STARTUP_DELAY_SEC} secondi)...", flush=True)
    await asyncio.sleep(STARTUP_DELAY_SEC)

    while True:
        try:
            print("[*] Connessione a Telegram in corso...", flush=True)
            await client.connect()
            is_auth = await client.is_user_authorized()
            print(f"[+] Connesso a Telegram! Autorizzato: {is_auth}", flush=True)

            if not is_auth:
                last_status = "unauthorized"
                print("[!] Sessione non autorizzata: rigenera TELEGRAM_SESSION.", flush=True)
                return

            last_status = "listening_all_filters"
            await client.run_until_disconnected()
            last_status = "disconnected"
            print("[!] Connessione Telethon chiusa, riconnessione tra 15s...", flush=True)
        except (AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError) as e:
            last_status = "session_revoked"
            print(f"[-] Sessione Telegram revocata/duplicata: {e}", flush=True)
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            last_status = "reconnecting"
            print(f"[-] Errore Telethon: {e} — riprovo tra 15s...", flush=True)
        finally:
            try:
                if client.is_connected():
                    await client.disconnect()
            except Exception:
                pass

        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(start_telegram())
    yield
    print("[*] Spegnimento container, disconnessione pulita da Telegram...", flush=True)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    if client and client.is_connected():
        await client.disconnect()


app = FastAPI(lifespan=lifespan)


@app.api_route("/", methods=["GET", "HEAD"])
def home():
    return {
        "status": "online",
        "telegram_status": last_status,
        "connected": bool(client and client.is_connected()),
        "filter_mode": "ALL_SIGNALS",
        "target_chat": TARGET_CHAT or "ALL",
        "altervista_url": ALTERVISTA_URL,
    }


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("cloud_listener:app", host="0.0.0.0", port=port)
