from helper.personal_task2 import extract_old_filename_prompt


def test_extracts_exact_rename_bot_prompt():
    prompt = (
        "Please Enter New Filename...\n\n"
        "Old File Name :- EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4"
    )
    assert extract_old_filename_prompt(prompt) == (
        "EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4"
    )


def test_ignores_unrelated_messages():
    assert extract_old_filename_prompt("Hello, send a file") is None
    assert extract_old_filename_prompt(
        "Please Enter New Filename...\nOld File Name :-"
    ) is None
    assert extract_old_filename_prompt(
        "Old File Name :- Show EP01.mkv"
    ) is None


async def _exercise_task2_handlers(monkeypatch):
    import asyncio
    import sys
    import types
    from copy import deepcopy
    from types import SimpleNamespace

    from helper.personal_task2 import handle_anime_file, handle_rename_prompt

    class FakeResult:
        def __init__(self, modified_count):
            self.modified_count = modified_count

    class FakeCollection:
        def __init__(self, initial=None):
            self.doc = deepcopy(initial)

        async def find_one(self, query):
            if self.doc and self.doc.get("_id") == query.get("_id"):
                return deepcopy(self.doc)
            return None

        async def update_one(self, query, update, upsert=False):
            if self.doc is None and upsert:
                self.doc = {"_id": query["_id"]}
            if self.doc is None or self.doc.get("_id") != query.get("_id"):
                return FakeResult(0)
            for key, expected in query.items():
                if key == "_id":
                    continue
                actual = self.doc.get(key)
                if isinstance(expected, dict) and "$ne" in expected:
                    if actual == expected["$ne"]:
                        return FakeResult(0)
                elif actual != expected:
                    return FakeResult(0)
            before = deepcopy(self.doc)
            if "$setOnInsert" in update and len(self.doc) == 1:
                self.doc.update(update["$setOnInsert"])
            if "$set" in update:
                self.doc.update(update["$set"])
            return FakeResult(1 if self.doc != before else 0)

    class FakeDatabase:
        def __init__(self):
            self.codeflixbots = self
            self.collections = {
                "anime_autopost_settings": FakeCollection({
                    "_id": "primary",
                    "anime_file_channel_id": -100777,
                    "rename_bot_id": 555,
                    "rename_format": "{title} Ep{episode} [{quality}].mkv",
                }),
                "anime_autopost_task2_state": FakeCollection(),
            }

        def __getitem__(self, name):
            return self.collections[name]

    fake_db_module = types.ModuleType("helper.database")
    fake_db_module.codeflixbots = FakeDatabase()
    monkeypatch.setitem(sys.modules, "helper.database", fake_db_module)

    class FakeClient:
        def __init__(self):
            self.forwarded = []

        async def forward_messages(self, **kwargs):
            self.forwarded.append(kwargs)

    client = FakeClient()
    source_message = SimpleNamespace(
        id=41,
        chat=SimpleNamespace(id=-100777),
        document=SimpleNamespace(file_name="EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4"),
        video=None,
        audio=None,
        animation=None,
    )
    await handle_anime_file(client, source_message)
    assert len(client.forwarded) == 1
    assert client.forwarded[0]["chat_id"] == 555

    # A second file is ignored while the first file is waiting for its prompt.
    second_message = SimpleNamespace(
        id=42,
        chat=SimpleNamespace(id=-100777),
        document=SimpleNamespace(file_name="Another Show EP07 720p.mkv"),
        video=None,
        audio=None,
        animation=None,
    )
    await handle_anime_file(client, second_message)
    assert len(client.forwarded) == 1

    class FakePrompt:
        id = 901
        chat = SimpleNamespace(id=555)
        from_user = SimpleNamespace(id=555)
        text = (
            "Please Enter New Filename...\n\n"
            "Old File Name :- EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4"
        )

        def __init__(self):
            self.replies = []

        async def reply_text(self, text, quote=True, parse_mode=None):
            self.replies.append((text, quote, parse_mode))

    prompt = FakePrompt()
    await handle_rename_prompt(client, prompt)
    assert prompt.replies == [("Boku ni Sefure ga Dekita Riyuu Ep06 [480p].mkv", True, None)]

    # The same prompt cannot be answered twice, and the next file can now start.
    await handle_rename_prompt(client, prompt)
    assert len(prompt.replies) == 1
    await handle_anime_file(client, second_message)
    assert len(client.forwarded) == 2


def test_channel_forward_and_prompt_reply_are_single_file_sequential(monkeypatch):
    import asyncio

    asyncio.run(_exercise_task2_handlers(monkeypatch))


def test_personal_handler_registration_is_idempotent(monkeypatch):
    import sys
    import types

    from helper.personal_task2 import install_personal_account_handlers

    class FakeMessageHandler:
        def __init__(self, callback, filter_value):
            self.callback = callback
            self.filter_value = filter_value

    fake_filters = types.SimpleNamespace(channel="channel-filter", private="private-filter")
    fake_pyrogram = types.ModuleType("pyrogram")
    fake_pyrogram.filters = fake_filters
    fake_handlers = types.ModuleType("pyrogram.handlers")
    fake_handlers.MessageHandler = FakeMessageHandler
    monkeypatch.setitem(sys.modules, "pyrogram", fake_pyrogram)
    monkeypatch.setitem(sys.modules, "pyrogram.handlers", fake_handlers)

    class FakeClient:
        def __init__(self):
            self.handlers = []

        def add_handler(self, handler, group=0):
            self.handlers.append((handler, group))

    client = FakeClient()
    assert install_personal_account_handlers(client) is True
    assert install_personal_account_handlers(client) is False
    assert len(client.handlers) == 2
    assert [group for _handler, group in client.handlers] == [50, 50]
