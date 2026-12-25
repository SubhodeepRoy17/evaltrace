"""Run with python examples/simple_agent.py to record a mock booking."""

from hashlib import sha256

from evaltrace.recorder import record, trace


@trace
def find_room(city: str) -> dict[str, str]:
    return {"city": city, "room": "B12"}


@trace
def book_room(room: str, nights: int) -> str:
    return f"Confirmed {room} for {nights} nights"


def main() -> None:
    prompt = "Book a room in Lisbon for two nights."
    metadata = {"model": "mock", "prompt_hash": sha256(prompt.encode()).hexdigest()}
    with record("cassettes/booking.json", metadata=metadata):
        offer = find_room("Lisbon")
        print(book_room(offer["room"], nights=2))


if __name__ == "__main__":
    main()
