import asyncio
from copy import deepcopy
from types import SimpleNamespace

from helper.personal_task3 import (
    _document_button_position,
    build_progress_post,
    handle_anime_file,
    handle_rename_bot_message,
    parse_progress_payload,
)
from helper.task3_batches import build_saved_batch_document, title_match_key


PROGRESS_SAMPLE = """⚡ Anime Post Progress  ⠋  [3m 35s]
▸ file anime title here S01 EP01 480p,720p,1080p...
▓▓▓▓░░░░░░ 44% • 1/4 Done • 3×Enc + 6×Up

1️⃣ 480ᴘ  [▓▓▓▓░░░░] 44%
   34.2/78.2 MB • 3.08x • 293 KB/s • 2m 33s
2️⃣ 720ᴘ  [▓▓░░░░░░] 29%
   54.0/188.5 MB • 2.01x • 466 KB/s • 4m 55s
3️⃣ 1080ᴘ [▓░░░░░░░] 21%
   111.5/528.9 MB • 1.48x • 199 KB/s • 35m 39s

📊 CPU: 77.8%  |  RAM: 11.6/31.3 GB (37.1%)"""


class FakeResult:
    def __init__(self, modified_count=1):
        self.modified_count = modified_count


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __aiter__(self):
        self._iterator = iter(self.documents)
        return self

    async def __anext__(self):
        try:
            return deepcopy(next(self._iterator))
        except StopIteration:
            raise StopAsyncIteration


class FakeCollection:
    def __init__(self, document=None):
        self.document = deepcopy(document)
        self.documents = [deepcopy(document)] if document else []

    def find(self, query):
        return FakeCursor(self.documents)

    async def find_one(self, query):
        if self.document is None:
            return None
        for key, expected in query.items():
            if self.document.get(key) != expected:
                return None
        return deepcopy(self.document)

    async def update_one(self, query, update, upsert=False):
        if self.document is None and upsert:
            self.document = {"_id": query.get("_id")}
        if self.document is None or self.document.get("_id") != query.get("_id"):
            return FakeResult(0)
        before = deepcopy(self.document)
        self.document.update(deepcopy(update.get("$set", {})))
        if "$setOnInsert" in update and len(before) == 1:
            self.document.update(deepcopy(update["$setOnInsert"]))
        self.documents = [deepcopy(self.document)]
        return FakeResult(1 if self.document != before else 0)


class FakeDatabase:
    def __init__(self):
        preset_names = {
            "480p": "Example Anime S01 Ep01 [480p].mkv",
            "720p": "Example Anime S01 Ep01 [720p].mkv",
            "1080p": "Example Anime S01 Ep01 [1080p].mkv",
        }
        self.collections = {
            "anime_autopost_settings": FakeCollection({
                "_id": "primary",
                "anime_file_channel_id": -100777,
                "rename_bot_id": 555,
                "rename_format": "{title} S{season} Ep{episode} [{quality}].mkv",
            }),
            "anime_autopost_task3_state": FakeCollection(),
            "anime_autopost_saved_batches": FakeCollection({
                "_id": "1:batch1", "user_id": 1, "batch_number": 1,
                "title": "Example Anime", "title_key": "example anime",
                "season": "01", "episode": "01", "filenames": preset_names,
            }),
            "anime_routes": FakeCollection(),
            "ongoing_channel_settings": FakeCollection({"_id": "global", "channels": []}),
        }

    def __getitem__(self, key):
        return self.collections[key]


class FakeBotPublisher:
    is_connected = True

    def __init__(self):
        self.sent = []
        self.edited = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=500 + len(self.sent))

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)


class FakeClient:
    def __init__(self):
        self.forwarded = []
        self.sent = []
        self._aniflix_bot_client = FakeBotPublisher()

    async def forward_messages(self, **kwargs):
        self.forwarded.append(kwargs)
        return []

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return SimpleNamespace(id=9000 + len(self.sent))


class FakePrompt:
    def __init__(self, filename, message_id):
        self.id = message_id
        self.chat = SimpleNamespace(id=555)
        self.from_user = SimpleNamespace(id=555)
        self.text = f"Please Enter New Filename...\n\nOld File Name :- {filename}"
        self.replies = []
        self.reply_markup = None
        self.clicked = []

    async def reply_text(self, text, quote=True, parse_mode=None):
        self.replies.append((text, quote, parse_mode))

    async def click(self, row, column, timeout=20):
        self.clicked.append((row, column, timeout))
        return SimpleNamespace(message="Document selected")


class FakeButtonMessage:
    def __init__(self, message_id):
        self.id = message_id
        self.chat = SimpleNamespace(id=555)
        self.from_user = SimpleNamespace(id=555)
        self.text = "Choose output type"
        self.reply_markup = SimpleNamespace(inline_keyboard=[[
            SimpleNamespace(text="📄 Document", callback_data=b"doc"),
            SimpleNamespace(text="Video", callback_data=b"video"),
        ]])
        self.clicked = []

    async def click(self, row, column, timeout=20):
        self.clicked.append((row, column, timeout))
        return SimpleNamespace(message="Document selected")


class FakeOutput:
    def __init__(self, filename, message_id):
        self.id = message_id
        self.chat = SimpleNamespace(id=555)
        self.from_user = SimpleNamespace(id=555)
        self.document = SimpleNamespace(file_name=filename)
        self.video = self.audio = self.animation = None
        self.text = None


def test_progress_parser_reads_aggregate_and_each_resolution_from_rename_bot():
    result = parse_progress_payload(PROGRESS_SAMPLE)
    assert result["overall"] == 44
    assert result["per_quality"] == {"480p": 44, "720p": 29, "1080p": 21}
    assert (result["done"], result["total"]) == (1, 4)
    assert result["workload"] == "3×Enc + 6×Up"
    assert "34.2/78.2 MB" in result["details"]["480p"]


def test_progress_renderer_places_overall_bar_under_anime_title():
    rendered = build_progress_post({
        "items": [{"title": "Example Anime", "season": "01", "episode": "03"}],
        "started_at": None,
        "progress_by_quality": {"480p": 44, "720p": 29, "1080p": 21},
        "overall_progress": 44,
        "progress_done": 1,
        "progress_total": 4,
        "progress_workload": "3×Enc + 6×Up",
    })
    assert "Example Anime S01 EP03" in rendered
    title_index = rendered.index("Example Anime")
    overall_index = rendered.index("44%")
    quality_index = rendered.index("480ᴘ")
    assert title_index < overall_index < quality_index
    assert "simulated display" in rendered


def test_progress_post_shows_measured_rename_time_for_each_quality():
    rendered = build_progress_post({
        "items": [
            {"title": "Example Anime", "season": "01", "episode": "03", "quality": "480p", "rename_duration_seconds": 2},
            {"quality": "720p", "rename_duration_seconds": 3},
            {"quality": "1080p", "rename_duration_seconds": 4},
        ],
        "started_at": None,
        "progress_by_quality": {"480p": 44, "720p": 29, "1080p": 21},
        "overall_progress": 44,
    })
    assert "Rename response: 2s" in rendered
    assert "Rename response: 3s" in rendered
    assert "Rename response: 4s" in rendered


def test_document_button_detection_only_selects_document_callback():
    message = FakeButtonMessage(1)
    assert _document_button_position(message) == (0, 0)


def test_document_button_detection_supports_normal_reply_keyboard():
    message = FakeButtonMessage(1)
    message.reply_markup = SimpleNamespace(keyboard=[[
        SimpleNamespace(text="Document"),
        SimpleNamespace(text="Video"),
    ]])
    assert _document_button_position(message) == (0, 0)


def test_progress_targets_include_all_global_and_anime_destinations(monkeypatch):
    import helper.personal_task3 as task3
    from helper.file_names import normalize_anime_title

    database = FakeDatabase()
    database.collections["ongoing_channel_settings"].document = {
        "_id": "global",
        "channels": [
            {"chat_id": -1001, "active": True},
            {"chat_id": "-1002", "active": True},
            {"chat_id": -1009, "active": False},
        ],
    }
    database.collections["anime_routes"].document = {
        "title_key": normalize_anime_title("Example Anime"),
        "individual_channel": -1003,
        "ongoing_channels": ["@ExampleOngoing"],
    }
    monkeypatch.setattr(task3, "_database", lambda: database)

    async def check():
        targets = await task3._progress_targets({
            "items": [{"title": "Example Anime"}],
        })
        assert targets == [-1001, -1002, -1003, "@ExampleOngoing"]

    asyncio.run(check())


def test_progress_post_is_sent_then_edited_in_each_configured_channel(monkeypatch):
    import sys
    import types
    import helper.personal_task3 as task3

    database = FakeDatabase()
    database.collections["ongoing_channel_settings"].document = {
        "_id": "global",
        "channels": [{"chat_id": -1001}, {"chat_id": -1002}],
    }
    monkeypatch.setattr(task3, "_database", lambda: database)

    class FakeBot:
        is_connected = True

        def __init__(self):
            self.sent = []
            self.edited = []

        async def send_message(self, **kwargs):
            self.sent.append(kwargs)
            return SimpleNamespace(id=500 + len(self.sent))

        async def edit_message_text(self, **kwargs):
            self.edited.append(kwargs)

    fake_bot = FakeBot()
    fake_personal = SimpleNamespace(_aniflix_bot_client=fake_bot)
    fake_manager_module = types.ModuleType("helper.personal_account")
    fake_manager_module.personal_account_manager = SimpleNamespace(client=fake_personal, bot_client=fake_bot)
    monkeypatch.setitem(sys.modules, "helper.personal_account", fake_manager_module)

    async def check():
        state = {
            "_id": "primary",
            "task_id": "test-task",
            "phase": "waiting_outputs",
            "source_chat_id": -100777,
            "rename_bot_id": 555,
            "items": [{"title": "Example Anime", "season": "01", "episode": "01"}],
            "progress_by_quality": {"480p": 44, "720p": 29, "1080p": 21},
            "overall_progress": 44,
            "started_at": None,
            "progress_posts": [],
        }
        await task3._save_state(state)
        await task3._publish_or_edit_progress(state)
        assert [item["chat_id"] for item in fake_bot.sent] == [-1001, -1002]
        saved = await task3._get_state()
        assert len(saved["progress_posts"]) == 2
        await task3._publish_or_edit_progress(saved)
        assert [item["chat_id"] for item in fake_bot.edited] == [-1001, -1002]

    asyncio.run(check())


def test_personal_handler_registration_is_idempotent(monkeypatch):
    import sys
    import types
    import helper.personal_task3 as task3

    class FakeHandler:
        def __init__(self, callback, filter_value):
            self.callback = callback
            self.filter_value = filter_value

    fake_filters = SimpleNamespace(channel="channel-filter", private="private-filter")
    fake_pyrogram = types.ModuleType("pyrogram")
    fake_pyrogram.filters = fake_filters
    fake_handlers = types.ModuleType("pyrogram.handlers")
    fake_handlers.MessageHandler = FakeHandler
    fake_handlers.EditedMessageHandler = FakeHandler
    monkeypatch.setitem(sys.modules, "pyrogram", fake_pyrogram)
    monkeypatch.setitem(sys.modules, "pyrogram.handlers", fake_handlers)

    class FakeHandlerClient:
        def __init__(self):
            self.handlers = []

        def add_handler(self, handler, group=0):
            self.handlers.append((handler, group))

    client = FakeHandlerClient()
    assert task3.install_personal_task3_handlers(client) is True
    assert task3.install_personal_task3_handlers(client) is False
    assert len(client.handlers) == 3
    assert all(group == 49 for _handler, group in client.handlers)


def test_task3_clicks_document_when_rename_bot_edits_prompt_message(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()
    filename = "Example Anime S01E01 480p.mkv"

    async def workflow():
        source = SimpleNamespace(
            id=1,
            chat=SimpleNamespace(id=-100777),
            document=SimpleNamespace(file_name=filename),
            video=None,
            audio=None,
            animation=None,
        )
        await handle_anime_file(client, source)
        prompt = FakePrompt(filename, 101)
        await handle_rename_bot_message(client, prompt)
        prompt.reply_markup = FakeButtonMessage(101).reply_markup
        # The same prompt is edited to add the Document/Video buttons.
        await handle_rename_bot_message(client, prompt)
        assert prompt.clicked == [(0, 0, 20)]
        state = await task3._get_state()
        assert state["phase"] == "awaiting_more_files"
        assert state["selected_count"] == 1

    asyncio.run(workflow())


def test_task3_forwards_sequentially_clicks_document_and_collects_outputs(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()

    def source_message(message_id, filename):
        return SimpleNamespace(
            id=message_id,
            chat=SimpleNamespace(id=-100777),
            document=SimpleNamespace(file_name=filename),
            video=None,
            audio=None,
            animation=None,
        )

    files = [
        "Example Anime S01E01 480p.mkv",
        "Example Anime S01E01 720p.mkv",
        "Example Anime S01E01 1080p.mkv",
    ]

    async def workflow():
        await handle_anime_file(client, source_message(1, files[0]))
        assert len(client.forwarded) == 1
        await handle_anime_file(client, source_message(2, files[1]))
        await handle_anime_file(client, source_message(3, files[2]))
        assert len(client.forwarded) == 1  # next file waits for Document click

        prompt1 = FakePrompt(files[0], 101)
        await handle_rename_bot_message(client, prompt1)
        assert prompt1.replies and prompt1.replies[0][0].endswith("[480p].mkv")
        button1 = FakeButtonMessage(201)
        await handle_rename_bot_message(client, button1)
        assert button1.clicked == [(0, 0, 20)]
        # /getlinkauto is sent once immediately after the first Document click,
        # before the next original file is forwarded.
        assert client.sent == [(-100777, "/getlinkauto")]
        assert len(client.forwarded) == 2

        prompt2 = FakePrompt(files[1], 102)
        await handle_rename_bot_message(client, prompt2)
        button2 = FakeButtonMessage(202)
        await handle_rename_bot_message(client, button2)
        assert len(client.forwarded) == 3

        prompt3 = FakePrompt(files[2], 103)
        await handle_rename_bot_message(client, prompt3)
        button3 = FakeButtonMessage(203)
        await handle_rename_bot_message(client, button3)
        assert client.sent == [(-100777, "/getlinkauto")]
        state = await task3._get_state()
        assert state["phase"] == "waiting_outputs"
        assert state["selected_count"] == 3

        # The first two outputs are only collected. No output is forwarded
        # until the third exact saved filename has also arrived.
        for index, quality in enumerate(("480p", "720p"), start=1):
            output_name = f"Example Anime S01 Ep01 [{quality}].mkv"
            await handle_rename_bot_message(client, FakeOutput(output_name, 300 + index))

        state = await task3._get_state()
        assert state["phase"] == "waiting_outputs"
        assert len(client.forwarded) == 3  # Only the three original files so far.

        output_name = "Example Anime S01 Ep01 [1080p].mkv"
        await handle_rename_bot_message(client, FakeOutput(output_name, 303))

        state = await task3._get_state()
        assert state["phase"] == "complete"
        assert len(state["outputs_forwarded"]) == 3
        # All three originals, then all three completed outputs, were forwarded.
        assert len(client.forwarded) == 6

    asyncio.run(workflow())


def test_progress_target_matches_route_when_filename_has_trailing_tamil_label(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    database.collections["ongoing_channel_settings"].document = {
        "_id": "global", "channels": [{"chat_id": -1001, "active": True}],
    }
    route = {
        "_id": "route1", "title": "Naruto Shippuden", "title_key": "naruto shippuden",
        "individual_channel": -1003,
    }
    database.collections["anime_routes"].document = None
    database.collections["anime_routes"].documents = [route]
    monkeypatch.setattr(task3, "_database", lambda: database)

    async def check():
        targets = await task3._progress_targets({
            "items": [{"title": "Naruto Shippuden Tamil"}],
        })
        assert targets == [-1001, -1003]

    asyncio.run(check())


def test_cancel_current_task_marks_state_cancelled_and_updates_posts(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    database.collections["anime_autopost_task3_state"].document = {
        "_id": "primary", "task_id": "cancel-me", "phase": "waiting_outputs",
        "items": [{"title": "Example Anime"}],
        "progress_posts": [{"chat_id": -1001, "message_id": 77}],
    }
    monkeypatch.setattr(task3, "_database", lambda: database)
    publisher = FakeBotPublisher()

    async def check():
        result = await task3.cancel_current_task(publisher)
        assert result["cancelled"] is True
        state = await task3._get_state()
        assert state["phase"] == "cancelled"
        assert state["progress_posts"] == []
        assert publisher.edited and publisher.edited[0]["chat_id"] == -1001
        second = await task3.cancel_current_task(publisher)
        assert second["cancelled"] is False

        # The next source upload starts a fresh Task 3 run after cancellation.
        client = FakeClient()
        source = SimpleNamespace(
            id=99,
            chat=SimpleNamespace(id=-100777),
            document=SimpleNamespace(file_name="Example Anime S01E01 480p.mkv"),
            video=None,
            audio=None,
            animation=None,
        )
        await handle_anime_file(client, source)
        restarted = await task3._get_state()
        assert restarted["phase"] == "awaiting_prompt"
        assert restarted["task_id"] != "cancel-me"
        assert len(client.forwarded) == 1

    asyncio.run(check())


def test_saved_batch_validation_keeps_exact_filenames_and_quality_map():
    names = [
        "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [480p] [ Tamil ].mkv",
        "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [720p] [ Tamil ].mkv",
        "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [1080p] [ Tamil ].mkv",
    ]
    saved = build_saved_batch_document(1, 999, names)
    assert saved["title_key"] == "blue box"
    assert saved["filenames"]["480p"] == names[0]
    assert saved["filenames"]["720p"] == names[1]
    assert saved["filenames"]["1080p"] == names[2]
    assert saved["filename_order"] == names


def test_saved_batch_rejects_wrong_quality_order_and_mixed_anime():
    import pytest

    good = [
        "Blue Box S02 E12 [480p].mkv",
        "Blue Box S02 E12 [720p].mkv",
        "Blue Box S02 E12 [1080p].mkv",
    ]
    with pytest.raises(ValueError, match="480p first"):
        build_saved_batch_document(1, 999, [good[1], good[0], good[2]])
    with pytest.raises(ValueError, match="same anime title"):
        build_saved_batch_document(1, 999, [good[0], "Naruto S02 E12 [720p].mkv", good[2]])


def test_task3_uses_quality_filename_even_when_upload_order_is_different(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    # The preset filenames need valid quality markers for the parser/output
    # matcher; keep distinctive but still exact quality labels.
    names = {
        "480p": "@ANIFLIX - Example Anime S01 Ep01 [480p] [exact 480].mkv",
        "720p": "@ANIFLIX - Example Anime S01 Ep01 [720p] [exact 720].mkv",
        "1080p": "@ANIFLIX - Example Anime S01 Ep01 [1080p] [exact 1080].mkv",
    }
    database.collections["anime_autopost_saved_batches"].document["filenames"] = names
    database.collections["anime_autopost_saved_batches"].documents = [
        database.collections["anime_autopost_saved_batches"].document
    ]
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()

    def source_message(message_id, quality):
        return SimpleNamespace(
            id=message_id,
            chat=SimpleNamespace(id=-100777),
            document=SimpleNamespace(file_name=f"Example Anime S01E01 {quality}.mkv"),
            video=None, audio=None, animation=None,
            caption=None,
        )

    async def workflow():
        await task3.handle_anime_file(client, source_message(1, "720p"))
        state = await task3._get_state()
        assert state["items"][0]["quality"] == "720p"
        assert state["items"][0]["generated_filename"] == names["720p"]

        await task3.handle_anime_file(client, source_message(2, "480p"))
        await task3.handle_anime_file(client, source_message(3, "1080p"))
        prompt = FakePrompt("Example Anime S01E01 720p.mkv", 501)
        await task3.handle_rename_bot_message(client, prompt)
        assert prompt.replies[0][0] == names["720p"]

    asyncio.run(workflow())


def test_real_progress_update_edits_all_global_and_matching_anime_channels(monkeypatch):
    import helper.personal_task3 as task3
    from helper.file_names import normalize_anime_title

    database = FakeDatabase()
    database.collections["ongoing_channel_settings"].document = {
        "_id": "global",
        "channels": [
            {"chat_id": -1001, "active": True},
            {"chat_id": -1002, "active": True},
        ],
    }
    database.collections["anime_routes"].document = {
        "_id": "route",
        "title": "Naruto Shippuden",
        "title_key": normalize_anime_title("Naruto Shippuden"),
        "individual_channel": -1003,
        "ongoing_channels": ["@NarutoOngoing"],
    }
    database.collections["anime_routes"].documents = [deepcopy(database.collections["anime_routes"].document)]
    monkeypatch.setattr(task3, "_database", lambda: database)
    publisher = FakeBotPublisher()
    personal = SimpleNamespace(_aniflix_bot_client=publisher)

    state = {
        "_id": "primary",
        "task_id": "progress-test",
        "phase": "waiting_outputs",
        "source_chat_id": -100777,
        "rename_bot_id": 555,
        "items": [{"title": "Naruto Shippuden Tamil", "season": "19", "episode": "408"}],
        "progress_by_quality": {},
        "started_at": None,
        "progress_posts": [],
    }

    async def check():
        await task3._save_state(state)
        message = SimpleNamespace(text=PROGRESS_SAMPLE.replace("file anime title here S01 EP01", "Naruto Shippuden Tamil S19 EP408"))
        await task3._handle_progress_message(personal, message, state)
        saved = await task3._get_state()
        assert saved["overall_progress"] == 44
        assert saved["progress_by_quality"] == {"480p": 44, "720p": 29, "1080p": 21}
        assert [item["chat_id"] for item in publisher.sent] == [-1001, -1002, -1003, "@NarutoOngoing"]
        assert len(saved["progress_posts"]) == 4

    asyncio.run(check())


def test_canceltask_command_is_registered_and_runs_from_private_bot_chat(monkeypatch):
    import importlib
    import sys
    import types

    class DummyFilter:
        def __and__(self, other):
            return self

    class DummyFilters:
        private = DummyFilter()

        @staticmethod
        def command(name):
            assert name == ["canceltask"]
            return DummyFilter()

    class DummyClient:
        @classmethod
        def on_message(cls, filter_value, group=0):
            return lambda callback: callback

    class DummyStopPropagation(Exception):
        pass

    fake_pyrogram = types.ModuleType("pyrogram")
    fake_pyrogram.Client = DummyClient
    fake_pyrogram.filters = DummyFilters
    fake_pyrogram.StopPropagation = DummyStopPropagation
    monkeypatch.setitem(sys.modules, "pyrogram", fake_pyrogram)
    sys.modules.pop("plugins.task3_commands", None)
    control = importlib.import_module("plugins.task3_commands")

    calls = []

    async def fake_cancel(bot_client=None):
        calls.append(bot_client)
        return {"cancelled": True, "title": "Example Anime", "progress_posts": 1}

    monkeypatch.setattr(control, "is_admin_user", lambda user: True)
    monkeypatch.setattr(control, "cancel_current_task", fake_cancel)

    class FakeMessage:
        from_user = SimpleNamespace(id=123)

        def __init__(self):
            self.replies = []

        async def reply_text(self, text):
            self.replies.append(text)

    async def check():
        client = SimpleNamespace()
        message = FakeMessage()
        try:
            await control.cancel_task3(client, message)
        except DummyStopPropagation:
            pass
        assert calls == [client]
        assert "Task 3 cancelled" in message.replies[0]

    asyncio.run(check())
    sys.modules.pop("plugins.task3_commands", None)


def test_first_uploaded_file_creates_progress_posts_immediately(monkeypatch):
    import helper.personal_task3 as task3
    from helper.file_names import normalize_anime_title

    database = FakeDatabase()
    database.collections["ongoing_channel_settings"].document = {
        "_id": "global", "channels": [{"chat_id": -1001, "active": True}],
    }
    route = {
        "_id": "route", "title": "Example Anime",
        "title_key": normalize_anime_title("Example Anime"),
        "individual_channel": -1002,
    }
    database.collections["anime_routes"].document = route
    database.collections["anime_routes"].documents = [deepcopy(route)]
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()
    source = SimpleNamespace(
        id=1,
        chat=SimpleNamespace(id=-100777),
        document=SimpleNamespace(file_name="Example Anime S01E01 480p.mkv"),
        video=None,
        audio=None,
        animation=None,
    )

    async def check():
        await handle_anime_file(client, source)
        state = await task3._get_state()
        assert state["phase"] == "awaiting_prompt"
        assert [item["chat_id"] for item in client._aniflix_bot_client.sent] == [-1001, -1002]
        assert len(state["progress_posts"]) == 2
        assert "0%" in client._aniflix_bot_client.sent[0]["text"]

    asyncio.run(check())


def test_task3_accepts_1080p_when_caption_has_quality_and_filename_is_generic(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()

    def source(message_id, filename, caption=""):
        return SimpleNamespace(
            id=message_id,
            chat=SimpleNamespace(id=-100777),
            caption=caption,
            document=SimpleNamespace(file_name=filename),
            video=None, audio=None, animation=None,
        )

    async def workflow():
        await handle_anime_file(client, source(1, "Example Anime S01E01 480p.mkv"))
        await handle_anime_file(client, source(2, "Example Anime S01E01 720p.mkv"))
        await handle_anime_file(
            client,
            source(3, "video.mp4", "Example Anime S01E01 1080p Tamil"),
        )
        state = await task3._get_state()
        assert [item["quality"] for item in state["items"]] == ["480p", "720p", "1080p"]
        assert len(client.forwarded) == 1  # remaining files still wait for Document clicks

    asyncio.run(workflow())


def test_task3_accepts_third_resolution_uploaded_after_second_document_selection(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()
    files = [
        "Example Anime S01E01 480p.mkv",
        "Example Anime S01E01 720p.mkv",
        "Example Anime S01E01 1080p.mkv",
    ]

    def source(message_id, filename):
        return SimpleNamespace(
            id=message_id, chat=SimpleNamespace(id=-100777),
            document=SimpleNamespace(file_name=filename),
            video=None, audio=None, animation=None,
        )

    async def workflow():
        await handle_anime_file(client, source(1, files[0]))
        await handle_rename_bot_message(client, FakePrompt(files[0], 101))
        await handle_rename_bot_message(client, FakeButtonMessage(201))
        assert len(client.forwarded) == 1
        assert client.sent == [(-100777, "/getlinkauto")]

        await handle_anime_file(client, source(2, files[1]))
        assert len(client.forwarded) == 2
        await handle_rename_bot_message(client, FakePrompt(files[1], 102))
        await handle_rename_bot_message(client, FakeButtonMessage(202))
        assert len(client.forwarded) == 2

        await handle_anime_file(client, source(3, files[2]))
        assert len(client.forwarded) == 3
        await handle_rename_bot_message(client, FakePrompt(files[2], 103))
        await handle_rename_bot_message(client, FakeButtonMessage(203))
        state = await task3._get_state()
        assert state["phase"] == "waiting_outputs"
        assert state["selected_count"] == 3
        assert client.sent == [(-100777, "/getlinkauto")]

    asyncio.run(workflow())


def test_task3_matches_source_title_to_the_correct_saved_batch_across_all_five(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    blue_box = {
        "_id": "999:batch1", "user_id": 999, "batch_number": 1,
        "title": "Blue Box", "title_key": "blue box", "season": "02", "episode": "12",
        "filenames": {
            "480p": "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [480p] [ Tamil ].mkv",
            "720p": "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [720p] [ Tamil ].mkv",
            "1080p": "@ANIFLIXANIMETAMIL -Blue Box S02 E12 [1080p] [ Tamil ].mkv",
        },
    }
    naruto = {
        "_id": "999:batch2", "user_id": 999, "batch_number": 2,
        "title": "Naruto Shippuden", "title_key": "naruto shippuden", "season": "19", "episode": "408",
        "filenames": {
            "480p": "@ANIFLIXANIMETAMIL -Naruto Shippuden S19 Ep408 [480p] [ Tamil ].mkv",
            "720p": "@ANIFLIXANIMETAMIL -Naruto Shippuden S19 Ep408 [720p] [ Tamil ].mkv",
            "1080p": "@ANIFLIXANIMETAMIL -Naruto Shippuden S19 Ep408 [1080p] [ Tamil ].mkv",
        },
    }
    database.collections["anime_autopost_saved_batches"].documents = [blue_box, naruto]
    monkeypatch.setattr(task3, "_database", lambda: database)

    source = SimpleNamespace(
        id=408,
        chat=SimpleNamespace(id=-100777),
        caption=None,
        document=SimpleNamespace(
            file_name="Naruto Shippuden Tamil - S19E408 [Tamil] 720p @Toonworld4all_Tamil.mkv"
        ),
        video=None, audio=None, animation=None,
    )

    async def check():
        item = task3._item_for_message(source)
        matched = await task3._find_matching_saved_batch(item)
        assert matched["batch_number"] == 2
        assert matched["title"] == "Naruto Shippuden"
        assert matched["filenames"]["720p"] == naruto["filenames"]["720p"]

    asyncio.run(check())


def test_task3_rejects_video_as_completed_output_even_when_filename_matches(monkeypatch):
    import helper.personal_task3 as task3

    database = FakeDatabase()
    monkeypatch.setattr(task3, "_database", lambda: database)
    client = FakeClient()

    async def check():
        state = {
            "_id": "primary", "task_id": "output-doc-only", "phase": "waiting_outputs",
            "items": [
                {"quality": quality, "generated_filename": f"Example Anime S01 Ep01 [{quality}].mkv", "output_message_id": None}
                for quality in task3.QUALITY_ORDER
            ],
            "seen_output_message_ids": [],
        }
        await task3._save_state(state)
        video_message = SimpleNamespace(
            id=700, chat=SimpleNamespace(id=555), from_user=SimpleNamespace(id=555),
            document=None,
            video=SimpleNamespace(file_name="Example Anime S01 Ep01 [480p].mkv"),
            audio=None, animation=None,
        )
        handled = await task3._handle_output_document(client, video_message, state)
        saved = await task3._get_state()
        assert handled is False
        assert not any(item.get("output_message_id") for item in saved["items"])
        assert client.forwarded == []

    asyncio.run(check())
