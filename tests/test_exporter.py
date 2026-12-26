from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path

import zstandard as zstd

from wxdump_muse import exporter
from tests._helpers import TempDirTestCase, key_for_file, make_encrypted_db

PASS = "wechat-test-pass"
TS = 1700000000


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


GROUP = "123456@chatroom"


class ExporterTest(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.db_storage = self.tmp / "db_storage"
        contact_db = self.db_storage / "contact" / "contact.db"
        make_encrypted_db(contact_db, PASS, """
            CREATE TABLE contact (
                username TEXT, alias TEXT, remark TEXT, nick_name TEXT, local_type INTEGER
            );
            INSERT INTO contact VALUES ('wxid_me', '', '我', '我', 1);
            INSERT INTO contact VALUES ('wxid_zhangsan', 'zs', '', '张三', 1);
            INSERT INTO contact VALUES ('wxid_lisi', '', '李四备注', '李四', 1);
            INSERT INTO contact VALUES ('123456@chatroom', '', '', '产品讨论群', 1);
        """)

        zst = zstd.ZstdCompressor().compress("周五前把文档发我".encode())
        appmsg = (
            "<msg><appmsg><title>接口文档</title><type>6</type></appmsg></msg>"
        )
        rows_group = [
            # local_id, server_id, local_type, sort_seq, real_sender_id, create_time, status, content, ct
            (1001, 501, 1, 1, 2, TS + 0, 2, "明天下午评审你参加吗？", 0),
            (1002, 502, 1, 2, 3, TS + 1, 2, zst, 4),
            (1003, 503, 1, 3, 1, TS + 2, 2, "收到，我来跟进", 0),
            (1004, 504, 3, 4, 2, TS + 3, 2, b"image-bytes", 0),
            (1005, 505, 49, 5, 3, TS + 4, 2, appmsg, 0),
            (1006, 506, 10000, 6, 0, TS + 5, 2, "张三撤回了一条消息", 0),
            (1007, 507, 1, 7, 2, TS + 6, 2, "wxid_zhangsan:\n带前缀的消息", 0),
            (1008, 508, 1, 8, 99, TS + 7, 2, "未知发送者", 0),
            (1009, 509, 1, 9, 3, TS + 8, 2, "@所有人 周五前提交", 0),
        ]
        rows_private = [
            (2001, 601, 1, 1, 2, TS + 10, 2, "在吗", 0),
            (2002, 602, 1, 2, 1, TS + 11, 2, "在的", 0),
        ]
        script_parts = [
            "CREATE TABLE Name2Id (user_name TEXT);",
            "INSERT INTO Name2Id(rowid, user_name) VALUES (1,'wxid_me'),(2,'wxid_zhangsan'),"
            "(3,'wxid_lisi'),(4,'123456@chatroom'),(5,'wxid_wangwu');",
        ]
        for table, rows in (
            (f"Msg_{_md5(GROUP)}", rows_group),
            (f"Msg_{_md5('wxid_zhangsan')}", rows_private),
        ):
            script_parts.append(
                f"CREATE TABLE {table} (local_id INTEGER, server_id INTEGER, local_type INTEGER,"
                " sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER,"
                " message_content BLOB, WCDB_CT_message_content INTEGER);"
            )
            for row in rows:
                vals = []
                for v in row:
                    if isinstance(v, (bytes, bytearray)):
                        vals.append("x'" + bytes(v).hex() + "'")
                    elif isinstance(v, str):
                        vals.append("'" + v.replace("'", "''") + "'")
                    else:
                        vals.append(str(v))
                script_parts.append(f"INSERT INTO {table} VALUES ({', '.join(vals)});")
        make_encrypted_db(self.db_storage / "message" / "message_0.db", PASS, "\n".join(script_parts))

    def _get_key(self, path: Path):
        if not path.exists():
            return None
        return key_for_file(path, PASS)

    def _cfg(self, **kw):
        defaults = dict(since_ts=0, include_private=False, include_media=False, include_appmsg=True, groups=(), tz_offset_hours=8)
        defaults.update(kw)
        return exporter.ExportConfig(**defaults)

    def test_group_export_normalization(self) -> None:
        result = exporter.export_messages(self.db_storage, self._get_key, self._cfg(), my_wxid="wxid_me")
        msgs = result.messages
        # text x5 (1001,1002,1003,1007,1008,1009 is 6) + appmsg 1 = 7
        texts = {m["text"]: m for m in msgs}
        self.assertIn("明天下午评审你参加吗？", texts)
        self.assertIn("周五前把文档发我", texts)          # zstd decoded
        self.assertIn("收到，我来跟进", texts)
        self.assertIn("[文件] 接口文档", texts)            # appmsg rendered
        self.assertIn("带前缀的消息", texts)               # sender prefix stripped
        self.assertIn("未知发送者", texts)
        self.assertIn("@所有人 周五前提交", texts)
        self.assertNotIn("张三撤回了一条消息", texts)        # system skipped
        # media skipped by default
        self.assertFalse(any(m["text"] == "[图片]" for m in msgs))
        # display names / types
        for m in msgs:
            self.assertEqual(m["chat"], "产品讨论群")
            self.assertEqual(m["chatType"], "group")
            self.assertEqual(m["app"], "wechat-db")
        self.assertEqual(texts["明天下午评审你参加吗？"]["sender"], "张三")
        self.assertEqual(texts["周五前把文档发我"]["sender"], "李四备注")
        self.assertEqual(texts["收到，我来跟进"]["sender"], "我")
        self.assertEqual(texts["带前缀的消息"]["sender"], "张三")
        self.assertEqual(texts["未知发送者"]["sender"], "未知成员")
        self.assertTrue(texts["@所有人 周五前提交"]["mentionAll"])
        # timestamp conversion + stable id
        first = texts["明天下午评审你参加吗？"]
        self.assertEqual(first["ts"], TS * 1000)
        self.assertEqual(len(first["id"]), 16)
        self.assertEqual(result.stats["shards"], 1)
        self.assertEqual(result.stats["private_skipped"], 1)
        # ids unique
        self.assertEqual(len({m["id"] for m in msgs}), len(msgs))

    def test_include_private(self) -> None:
        result = exporter.export_messages(
            self.db_storage, self._get_key, self._cfg(include_private=True), my_wxid="wxid_me"
        )
        private = [m for m in result.messages if m["chatType"] == "private"]
        self.assertEqual({m["text"] for m in private}, {"在吗", "在的"})
        self.assertEqual({m["chat"] for m in private}, {"张三"})
        self.assertEqual({m["sender"] for m in private}, {"张三", "我"})

    def test_include_media(self) -> None:
        result = exporter.export_messages(
            self.db_storage, self._get_key, self._cfg(include_media=True), my_wxid="wxid_me"
        )
        self.assertIn("[图片]", {m["text"] for m in result.messages})

    def test_since_filter(self) -> None:
        result = exporter.export_messages(
            self.db_storage, self._get_key, self._cfg(since_ts=TS + 4), my_wxid="wxid_me"
        )
        times = [m["ts"] // 1000 for m in result.messages]
        self.assertTrue(times)
        self.assertGreaterEqual(min(times), TS + 4)
        self.assertEqual(result.stats["max_create_time"], TS + 8)

    def test_groups_filter(self) -> None:
        result = exporter.export_messages(
            self.db_storage, self._get_key, self._cfg(groups=("不存在的群",)), my_wxid="wxid_me"
        )
        self.assertEqual(result.messages, [])
        result = exporter.export_messages(
            self.db_storage, self._get_key, self._cfg(groups=("产品讨论群",)), my_wxid="wxid_me"
        )
        self.assertTrue(result.messages)

    def test_unlock_failure_raises_export_error(self) -> None:
        with self.assertRaises(exporter.ExportError):
            exporter.export_messages(
                self.db_storage, lambda p: None, self._cfg(), my_wxid="wxid_me"
            )

    def test_export_records_feed_summarizer(self) -> None:
        result = exporter.export_messages(self.db_storage, self._get_key, self._cfg(), my_wxid="wxid_me")
        batch = self.tmp / "batch.json"
        batch.write_text(json.dumps({"messages": result.messages}, ensure_ascii=False), encoding="utf-8")
        inbox = self.tmp / "inbox"
        inbox.mkdir()
        lines = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in result.messages)
        (inbox / "2023-11-15.jsonl").write_text(lines, encoding="utf-8")
        import os
        import subprocess
        import sys
        script = Path(__file__).resolve().parent.parent / "muse" / "wechat-summarize.py"
        env = {**os.environ, "ME_NAMES": "", "MY_NAMES": ""}
        proc = subprocess.run(
            [sys.executable, str(script), "--date", "2023-11-15", "--inbox-dir", str(inbox),
             "--out-dir", str(self.tmp / "daily")],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("微信摘要", proc.stdout)
        self.assertTrue((self.tmp / "daily" / "2023-11-15.md").exists())


if __name__ == "__main__":
    unittest.main()
