"""2 Dec 2026: while the model generates, the chat server must keep answering (Stop, Go, gripper), and a question
being answered can be stopped. The model call runs in a thread (read_agent.ask)."""
import asyncio
import time

import read_agent as P6


class SlowBackend:
    """A model that takes 1 s to answer and calls no tool."""
    def chat(self, messages, tools):
        time.sleep(1.0)
        return {"role": "assistant", "content": "done"}, []


def test_the_event_loop_is_free_while_the_model_generates():
    async def main():
        task = asyncio.create_task(P6.ask(SlowBackend(), {}, [], "sys", "q", 3))
        t0 = time.time()
        await asyncio.sleep(0.1)               # another request (a Stop) is served at once
        served = time.time() - t0
        answer, calls, sec = await task
        return served, answer
    served, answer = asyncio.run(main())
    assert served < 0.5 and answer == "done"


def test_a_question_can_be_stopped():
    async def main():
        task = asyncio.create_task(P6.ask(SlowBackend(), {}, [], "sys", "q", 3))
        await asyncio.sleep(0.1)
        t0 = time.time()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return time.time() - t0
        return None
    stopped = asyncio.run(main())
    assert stopped is not None and stopped < 0.5


class RepeatingBackend:
    """A model that asks for the same reading again and again (the trial question of 2 Dec, 11:13)."""
    def __init__(self):
        self.seen = []

    def chat(self, messages, tools):
        if messages[-1]["role"] == "tool" and messages[-1]["content"].startswith("ERROR: this exact call"):
            return {"role": "assistant", "content": "stopped repeating"}, []
        return {"role": "assistant", "content": ""}, [("c1", "read", {"keys": "station_running"})]

    def tool_message(self, call_id, name, result):
        self.seen.append(result)
        return {"role": "tool", "content": result}


def test_the_same_call_is_refused_after_max_same_in_the_chat():
    b = RepeatingBackend()
    answer, calls, _ = asyncio.run(P6.ask(b, {}, [], "sys", "q", 20, local={"read": lambda a: "0"}, max_same=3))
    assert answer == "stopped repeating" and len(calls) == 4 and not calls[-1]["ok"]
    b2 = RepeatingBackend()                            # the test runs of the thesis: no limit, as before
    answer, calls, _ = asyncio.run(P6.ask(b2, {}, [], "sys", "q", 5, local={"read": lambda a: "0"}))
    assert len(calls) == 5 and all(c["ok"] for c in calls)
