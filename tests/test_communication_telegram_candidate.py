from scripts.communication_preparation.telegram_read_candidate import TelegramReadCandidate
import unittest


class TelegramPreparationTests(unittest.TestCase):
    account = {"@type": "user", "id": 11, "type": {"@type": "userTypeRegular"}}
    ready = {"@type": "authorizationStateReady"}
    chat = {"@type": "chat", "id": -42, "title": "Ali", "type": {"@type": "chatTypeBasicGroup", "basic_group_id": 42}}

    def message(self, mid=5, **changes):
        return dict({"@type": "message", "id": mid, "chat_id": -42, "date": 1797339000,
                     "content": {"@type": "messageText", "text": {"@type": "formattedText", "text": "private text"}}}, **changes)

    def reader(self, *responses):
        calls, queue = [], iter(responses)
        def call(request):
            calls.append(request)
            return next(queue)
        return TelegramReadCandidate(call, 11), calls

    def history(self, reader, **changes):
        fields = dict(peer_kind="chatTypeBasicGroup", peer_id=42)
        fields.update(changes)
        return reader.history_page(-42, **fields)

    def test_same_account_and_group_read_only(self):
        reader, calls = self.reader(self.ready, self.account, self.chat,
                                    {"@type": "messages", "messages": [self.message(), self.message(4)]},
                                    self.chat, self.ready, self.account)
        page = self.history(reader)
        self.assertEqual([x.message_id for x in page.items], [5, 4])
        self.assertEqual(page.items[0].text, "private text")
        self.assertNotIn("private text", repr(page.items[0]))
        self.assertEqual([c["@type"] for c in calls], ["getAuthorizationState", "getMe", "getChat", "getChatHistory", "getChat", "getAuthorizationState", "getMe"])
        self.assertIs(calls[3]["only_local"], True)

    def test_same_title_wrong_group_not_read(self):
        wrong = dict(self.chat, type={"@type": "chatTypeBasicGroup", "basic_group_id": 43})
        reader, calls = self.reader(self.ready, self.account, wrong)
        with self.assertRaisesRegex(ValueError, "chat_identity_mismatch"):
            self.history(reader)
        self.assertEqual(len(calls), 3)

    def test_bot_and_other_account_rejected(self):
        for account in (dict(self.account, id=12), dict(self.account, type={"@type": "userTypeBot"})):
            reader, calls = self.reader(self.ready, account)
            with self.assertRaisesRegex(ValueError, "account_mismatch"):
                self.history(reader)
            self.assertEqual(len(calls), 2)

    def test_wrong_chat_or_repeat_message_rejected(self):
        for messages in ([self.message(chat_id=-43)], [self.message(), self.message()]):
            reader, _ = self.reader(self.ready, self.account, self.chat, {"@type": "messages", "messages": messages})
            with self.assertRaises(ValueError):
                self.history(reader)

    def test_account_change_before_return_rejected(self):
        reader, _ = self.reader(self.ready, self.account, self.chat, {"@type": "messages", "messages": []},
                                self.chat, self.ready, dict(self.account, id=12))
        with self.assertRaisesRegex(ValueError, "account_mismatch"):
            self.history(reader)

    def test_no_login_or_read_on_invalid_scope(self):
        reader, calls = self.reader()
        with self.assertRaisesRegex(ValueError, "invalid_history_scope"):
            self.history(reader, limit=101)
        self.assertEqual(calls, [])
