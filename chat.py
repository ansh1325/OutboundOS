import asyncio
import sys
from database import init_db
from core.targeting_chat import targeting_chat


async def run_terminal_chat():
    init_db()
    session = targeting_chat.create_session()
    sid = session["session_id"]

    print("\n" + "=" * 64)
    print("  OutboundOS — Interactive Targeting Strategist (CLI)")
    print("  Type 'exit' or 'quit' anytime. Confirm in plain English to launch.")
    print("=" * 64 + "\n")
    print(f"Strategist: {session['messages'][0]['content']}\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting Targeting Chat.")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "q"):
            print("Goodbye!")
            break

        res = await targeting_chat.process_message(
            session_id=sid,
            user_message=user_input,
            launch_background=False,
        )
        print(f"\nStrategist: {res['reply']}\n")

        if res.get("launched"):
            print(f"[OK] Campaign #{res.get('campaign_id')} is active and targeting!\n")
            break


if __name__ == "__main__":
    try:
        asyncio.run(run_terminal_chat())
    except KeyboardInterrupt:
        sys.exit(0)
