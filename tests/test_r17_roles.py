"""R17：名单里没有的聊天表也要读出来。坏掉的已登记表仍然让这次同步暂停。"""

import json
import sqlite3
import unittest
from pathlib import Path

from memory_symbiosis.adapters.eve import EveAdapter


def _message(client: str, text: str) -> tuple:
    body = json.dumps({"textElem": {"content": text}}, ensure_ascii=False)
    return (client, "s-" + client, "10001", "other", body, 1)


class R17RoleEnumTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path("build") / "r17-role-test"
        if self.work.exists():
            import shutil
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        self.db = self.work / "OpenIM_v3_10001.db"

    def _base(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db)
        connection.execute("CREATE TABLE local_conversations (conversation_id TEXT, show_name TEXT)")
        return connection

    def _add(self, connection: sqlite3.Connection, role: str, name: str | None, messages: list, listed: bool) -> None:
        if listed:
            connection.execute("INSERT INTO local_conversations VALUES (?, ?)", (role, name))
        connection.execute(
            f'''CREATE TABLE "chat_logs_{role}" (
                client_msg_id TEXT, server_msg_id TEXT, send_id TEXT, recv_id TEXT,
                content TEXT, send_time INTEGER)'''
        )
        connection.executemany(
            f'INSERT INTO "chat_logs_{role}" VALUES (?, ?, ?, ?, ?, ?)',
            messages,
        )

    def test_orphan_tables_join_the_listed_roles(self) -> None:
        connection = self._base()
        self._add(connection, "si_jia", "角色甲", [_message("a", "同一句虚构原话"), _message("b", "同一句虚构原话")], True)
        self._add(connection, "si_yi", "角色乙", [_message("c", "角色乙你好")], True)
        self._add(connection, "si_bing", None, [_message("d", "角色丙的第一句")], False)
        self._add(connection, "si_ding", None, [_message("e", "角色丁的第一句")], False)
        connection.execute("INSERT INTO local_conversations VALUES (?, ?)", ("bad id", "不该挡住别人"))
        connection.commit()
        connection.close()
        lanes = EveAdapter()._read(self.db, "10001")
        found = [lane.role_id for lane, _ in lanes]
        self.assertEqual(found, ["si_jia", "si_yi", "si_bing", "si_ding"])
        jia = [messages for lane, messages in lanes if lane.role_id == "si_jia"][0]
        self.assertEqual(len(jia), 2)
        self.assertEqual(jia[0].text, jia[1].text)

    def test_listed_bad_schema_still_pauses(self) -> None:
        connection = self._base()
        connection.execute("INSERT INTO local_conversations VALUES (?, ?)", ("si_alpha", "测试角色甲"))
        connection.execute('CREATE TABLE "chat_logs_si_alpha" (client_msg_id TEXT)')
        connection.commit()
        connection.close()
        with self.assertRaises(sqlite3.Error):
            EveAdapter()._read(self.db, "10001")
