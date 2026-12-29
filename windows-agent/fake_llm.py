"""A scripted stand-in for the language model, for tests. Everything else in the stack stays real."""
import re
from pathlib import Path

INDEX = re.compile(r"\[(\d+)\]<([a-zA-Z]+)([^>]*)>")


class ScriptedLLM:
    provider = "scripted"
    model = "scripted"
    model_name = "scripted"
    name = "scripted"

    def __init__(self, plan, site_url, dump=None):
        self.plan, self.site_url, self.dump, self.calls = list(plan), site_url, dump, 0

    def find(self, text, needle):
        matches = list(INDEX.finditer(text))
        needle = needle.lower()
        for match in matches:  # 1) the element's own tag line (inputs, textareas)
            end = text.find("\n", match.start())
            if needle in text[match.start(): end if end > 0 else len(text)].lower():
                return int(match.group(1))
        for pos, match in enumerate(matches):  # 2) text under a button or link
            if match.group(2).lower() in ("button", "a"):
                stop = matches[pos + 1].start() if pos + 1 < len(matches) else len(text)
                if needle in text[match.start(): stop].lower():
                    return int(match.group(1))
        raise LookupError(f"no element with {needle!r} in the browser state")

    async def ainvoke(self, messages, output_format=None, **kwargs):
        from browser_use.llm.views import ChatInvokeCompletion
        self.calls += 1

        def text_of(message):
            body = message.content
            return body if isinstance(body, str) else " ".join(
                getattr(part, "text", "") for part in body if hasattr(part, "text"))

        texts = [text_of(m) for m in messages]
        content = next((t for t in reversed(texts) if INDEX.search(t)), texts[-1])
        if self.dump:
            Path(self.dump).write_text(content, encoding="utf-8")
        kind, arg = self.plan[0] if self.plan else ("done", {"text": "script exhausted", "success": False})
        if kind == "navigate":
            action = {"navigate": {"url": self.site_url, "new_tab": False}}
        elif kind == "input":
            action = {"input": {"index": self.find(content, arg[0]), "text": arg[1]}}
        elif kind == "click":
            action = {"click": {"index": self.find(content, arg)}}
        elif kind == "wait":
            action = {"wait": {"seconds": arg}}
        else:
            action = {"done": arg}
        if self.plan:
            self.plan.pop(0)
        payload = {"thinking": "", "evaluation_previous_goal": "ok", "memory": "", "next_goal": f"scripted {kind}",
                   "action": [action]}
        return ChatInvokeCompletion(completion=output_format.model_validate(payload), usage=None)


FORM = [("navigate", None), ("input", ("name", "Test User")), ("input", ("email", "test@example.com")),
        ("input", ("message", "hello")), ("click", "Send"),
        ("done", {"text": "finished the form", "success": True})]
WAITING = [("navigate", None)] + [("wait", 2)] * 60


def install(plan, site_url):
    """Make `from browser_use.llm import ChatOpenRouter` return a scripted model."""
    import browser_use.llm as module
    fake = ScriptedLLM(plan, site_url)
    module.ChatOpenRouter = lambda **kw: fake
    return fake
