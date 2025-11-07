#!/usr/bin/env python3
"""
Telethon userbot: send words one by one from words.txt
- Saves api_id, api_hash and phone to <session>.config.json on first successful run.
- Reuses saved config and session file for future runs (no phone/code prompts).
Usage:
    python send_words_userbot.py --to me --delay 2 --session mysession

Dependencies:
    pip install telethon
"""
import argparse
import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from time import time

from telethon import TelegramClient, errors

# -------------- CONFIG / Defaults --------------
DEFAULT_SESSION = "session"
WORDS_FILE = "words.txt"
PROGRESS_FILE_TEMPLATE = "{}.progress.json"  # {session}.progress.json
CONFIG_FILE_TEMPLATE = "{}.config.json"  # {session}.config.json
CHECKPOINT_EVERY = 50  # save progress every N messages

# -------------- Helper functions --------------
def load_words(path: Path):
    if not path.exists():
        raise FileNotFoundError(f"Words file not found: {path.resolve()}")
    with path.open("r", encoding="utf-8") as f:
        lines = [line.strip() for line in f.readlines()]
    # Filter out empty lines and comment lines
    words = [w for w in lines if w and not w.startswith("#")]
    return words


def save_progress(progress_path: Path, data: dict):
    tmp = progress_path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(progress_path)


def load_progress(progress_path: Path):
    if progress_path.exists():
        try:
            with progress_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def load_config(config_path: Path):
    if config_path.exists():
        try:
            with config_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_config(config_path: Path, data: dict):
    tmp = config_path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(config_path)


# -------------- Main sending logic --------------
async def run(args):
    session_name = args.session or DEFAULT_SESSION
    progress_file = Path(PROGRESS_FILE_TEMPLATE.format(session_name))
    config_file = Path(CONFIG_FILE_TEMPLATE.format(session_name))
    words_path = Path(args.words or WORDS_FILE)

    # Load credentials: environment -> config file -> prompt and save
    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")

    config = load_config(config_file)
    if not api_id or not api_hash:
        api_id = api_id or config.get("api_id")
        api_hash = api_hash or config.get("api_hash")

    if not api_id or not api_hash:
        print("Enter your Telegram API credentials (get them from https://my.telegram.org).")
        api_id = input("API ID: ").strip()
        api_hash = input("API HASH: ").strip()
        # save to config immediately (will be overwritten later with phone after sign-in)
        config["api_id"] = api_id
        config["api_hash"] = api_hash
        save_config(config_file, config)
        print(f"Saved API credentials to {config_file}")

    # Create client (session file will be session_name.session)
    client = TelegramClient(session_name, int(api_id), api_hash)

    # Graceful shutdown flag
    stopping = {"flag": False}

    def _signal_handler(sig, frame):
        print("\nReceived stop signal. Will stop after current message and save progress...")
        stopping["flag"] = True

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    # Connect and authorize if needed
    print("Connecting Telegram client (will create or reuse session file)...")
    try:
        await client.connect()
    except Exception as e:
        print("Failed to connect client:", e)
        return

    try:
        if not await client.is_user_authorized():
            # If not authorized, prompt for phone and code (first-time run)
            phone = config.get("phone")
            if not phone:
                phone = input("Enter your phone (international format, e.g. +998901234567): ").strip()
            try:
                sent = await client.send_code_request(phone)
            except Exception as e:
                print("Failed to send code request:", e)
                await client.disconnect()
                return

            code = input("Enter the code you received: ").strip()
            try:
                # Try sign in. Telethon may ask for password if 2FA enabled.
                await client.sign_in(phone=phone, code=code)
            except errors.SessionPasswordNeededError:
                pwd = input("Two-step verification password required. Enter your password: ").strip()
                await client.sign_in(password=pwd)
            except Exception as e:
                print("Sign-in failed:", e)
                await client.disconnect()
                return

            # Save phone in config
            config["phone"] = phone
            config["api_id"] = str(api_id)
            config["api_hash"] = str(api_hash)
            save_config(config_file, config)
            print(f"Authorization successful — saved config to {config_file}")
        else:
            # already authorized -> ensure config contains api credentials
            if not config.get("api_id") or not config.get("api_hash"):
                config["api_id"] = str(api_id)
                config["api_hash"] = str(api_hash)
                save_config(config_file, config)

        # Resolve destination entity
        dest = (args.to or "me").strip()
        if dest.lower() == "me":
            entity = "me"
        else:
            # if numeric id provided, convert to int
            if dest.lstrip("-").isdigit():
                try:
                    entity = int(dest)
                except Exception:
                    entity = dest
            else:
                # could be username or chat name
                try:
                    entity = await client.get_entity(dest)
                except Exception as e:
                    print(f"Failed to resolve target '{dest}': {e}")
                    await client.disconnect()
                    return

        # Load word list
        try:
            words = load_words(words_path)
        except FileNotFoundError as e:
            print(e)
            await client.disconnect()
            return

        if not words:
            print("No words found in", words_path)
            await client.disconnect()
            return

        # Load progress
        progress = load_progress(progress_file)
        start_index = int(progress.get("index", 0))
        total = len(words)
        print(f"Loaded {total} words. Starting from index {start_index} (0-based).")

        sent_count = 0
        i = start_index
        last_save = time()

        try:
            fail_count = 0
            failed_words = []

            while i < total:
                if stopping["flag"]:
                    print("Stopping requested by user.")
                    break

                word = words[i]

                try:
                    await client.send_message(entity, word)
                    sent_count += 1
                    print(f"[{i}/{total-1}] Sent: {word}")
                except errors.FloodWaitError as fe:
                    wait = int(fe.seconds) + 1
                    print(f"FloodWaitError: must wait {wait} seconds. Sleeping...")
                    await asyncio.sleep(wait)
                    continue
                except Exception as exc:
                    # This is where we count failed sends
                    fail_count += 1
                    failed_words.append(word)
                    print(f"[{i}/{total-1}] Failed to send word '{word}' -> Fail count: {fail_count}")
                    # wait a little and continue
                    await asyncio.sleep(1)
                    i += 1  # move to next word even if failed
                    continue

                i += 1

                # checkpointing
                if sent_count % CHECKPOINT_EVERY == 0 or (time() - last_save) > 60:
                    progress_data = {
                        "index": i,
                        "sent_total": sent_count,
                        "fail_count": fail_count,
                        "timestamp": int(time())
                    }
                    save_progress(progress_file, progress_data)
                    last_save = time()
                    print(f"Saved progress at index {i} to {progress_file}")

                await asyncio.sleep(args.delay)


    # final save progress
            progress_data = {"index": i, "sent_total": sent_count, "timestamp": int(time())}
            save_progress(progress_file, progress_data)
            print("Finished run or stopped. Final progress saved:", progress_data)

        finally:
            await client.disconnect()
            print("Client disconnected. Bye.")

    finally:
        if not client.is_connected():
            # already disconnected
            pass


# -------------- CLI --------------
def main():
    parser = argparse.ArgumentParser(description="Telethon userbot: send words from a file one by one.")
    parser.add_argument("--session", "-s", help="session name (default 'session')", default=DEFAULT_SESSION)
    parser.add_argument("--words", "-w", help=f"path to words file (default '{WORDS_FILE}')", default=WORDS_FILE)
    parser.add_argument("--to", "-t", help="destination: 'me', @username, or chat id", default="me")
    parser.add_argument("--delay", "-d", help="delay between messages in seconds (float)", default=2.0, type=float)
    args = parser.parse_args()

    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nKeyboardInterrupt. Exiting.")
        sys.exit(0)


if __name__ == "__main__":
    main()
