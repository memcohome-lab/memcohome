package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase
import java.io.File

/** 只编进测试包。不调用 su，也不读取 EVE。 */
object FictionalSource : ChatSource {
    override val appId = "fixture-chat"
    override val displayName = "虚构测试"
    override val scriptAsset = ""
    const val account = "10001"
    const val lane = "phone-probe"

    fun write(file: File, includeLater: Boolean, includeNinth: Boolean = false) {
        if (file.exists()) file.delete()
        val database = SQLiteDatabase.openOrCreateDatabase(file, null)
        try {
            database.execSQL("CREATE TABLE probe_lane(id TEXT, name TEXT)")
            database.execSQL(
                "CREATE TABLE probe_message(lane TEXT, message_id TEXT, sender TEXT, sent_at TEXT, body TEXT, fingerprint TEXT)",
            )
            database.execSQL("INSERT INTO probe_lane(id, name) VALUES(?, ?)", arrayOf(lane, "虚构手机"))
            val rows = mutableListOf<Int>()
            rows.addAll(0 until 3)
            if (includeLater) rows.addAll(3 until 8)
            if (includeNinth) rows.add(8)
            for (number in rows) {
                val client = "p$number"
                val serverId = "q$number"
                val text = "虚构手机甲" + number.toString().padStart(3, '0')
                val sent = "2024-07-01T00:00:" + number.toString().padStart(2, '0') + "Z"
                val sender = if (number % 2 == 0) "me" else "companion"
                val id = Protocol.messageId(account, lane, client, serverId)
                val fingerprint = Protocol.fingerprint(id, sender, sent, text, "none")
                database.execSQL(
                    "INSERT INTO probe_message(lane, message_id, sender, sent_at, body, fingerprint) VALUES(?, ?, ?, ?, ?, ?)",
                    arrayOf(lane, id, sender, sent, text, fingerprint),
                )
            }
        } finally {
            database.close()
        }
    }

    /** 甲、乙写在名单里。丙、丁只在消息表里，用来复现「四个只看见两个」。 */
    fun writeFour(file: File, includeLater: Boolean) {
        if (file.exists()) file.delete()
        val database = SQLiteDatabase.openOrCreateDatabase(file, null)
        try {
            database.execSQL("CREATE TABLE probe_lane(id TEXT, name TEXT)")
            database.execSQL(
                "CREATE TABLE probe_message(lane TEXT, message_id TEXT, sender TEXT, sent_at TEXT, body TEXT, fingerprint TEXT, image_status TEXT, role_name TEXT)",
            )
            database.execSQL("INSERT INTO probe_lane(id, name) VALUES(?, ?)", arrayOf("si_jia", "角色甲"))
            database.execSQL("INSERT INTO probe_lane(id, name) VALUES(?, ?)", arrayOf("si_yi", "角色乙"))
            fun add(role: String, name: String, client: String, text: String, sender: String, sent: String, image: String) {
                val id = Protocol.messageId(account, role, client, "s-$client")
                val fingerprint = Protocol.fingerprint(id, sender, sent, text, image)
                database.execSQL(
                    "INSERT INTO probe_message(lane, message_id, sender, sent_at, body, fingerprint, image_status, role_name) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                    arrayOf(role, id, sender, sent, text, fingerprint, image, name),
                )
            }
            add("si_jia", "角色甲", "a", "同一句虚构原话", "me", "2024-07-01T00:00:01Z", "none")
            add("si_jia", "角色甲", "b", "同一句虚构原话", "companion", "2024-07-01T00:00:02Z", "none")
            add("si_jia", "角色甲", "c", "角色甲的照片没有保存下来", "companion", "2024-07-01T00:00:03Z", "missing")
            add("si_bing", "角色丙", "e", "角色丙的第一句", "companion", "2024-07-01T00:00:05Z", "none")
            add("si_ding", "角色丁", "f", "角色丁的第一句", "me", "2024-07-01T00:00:06Z", "none")
            if (includeLater) {
                add("si_yi", "角色乙", "d", "角色乙你好，这句改过", "companion", "2024-07-01T00:00:04Z", "none")
                add("si_jia", "角色甲", "g", "角色甲后来又说了一句", "me", "2024-07-02T00:00:01Z", "none")
            } else {
                add("si_yi", "角色乙", "d", "角色乙你好", "companion", "2024-07-01T00:00:04Z", "none")
            }
        } finally {
            database.close()
        }
    }

    fun listedOnly(db: SQLiteDatabase): Int {
        db.rawQuery("SELECT COUNT(*) FROM probe_lane", null).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    override fun readConversations(db: SQLiteDatabase): List<ConversationHead> {
        val names = linkedMapOf<String, String>()
        db.rawQuery("SELECT id, name FROM probe_lane", null).use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getString(0)?.trim().orEmpty()
                if (id.isEmpty()) continue
                val shown = cursor.getString(1)?.trim().orEmpty()
                names.putIfAbsent(id, if (shown.isEmpty()) "未命名聊天对象" else shown)
            }
        }
        if (hasColumn(db, "probe_message", "role_name")) {
            db.rawQuery("SELECT lane, role_name FROM probe_message", null).use { cursor ->
                while (cursor.moveToNext()) {
                    val id = cursor.getString(0)?.trim().orEmpty()
                    if (id.isEmpty()) continue
                    val shown = cursor.getString(1)?.trim().orEmpty()
                    names.putIfAbsent(id, if (shown.isEmpty()) "未命名聊天对象" else shown)
                }
            }
        } else {
            db.rawQuery("SELECT DISTINCT lane FROM probe_message", null).use { cursor ->
                while (cursor.moveToNext()) {
                    val id = cursor.getString(0)?.trim().orEmpty()
                    if (id.isEmpty()) continue
                    names.putIfAbsent(id, "未命名聊天对象")
                }
            }
        }
        return names.map { (id, name) ->
            var count = 0
            db.rawQuery("SELECT COUNT(*) FROM probe_message WHERE lane=?", arrayOf(id)).use { cursor ->
                if (cursor.moveToFirst()) count = cursor.getInt(0)
            }
            ConversationHead(id, name, sourceCount = count)
        }
    }

    override fun readPage(
        db: SQLiteDatabase,
        account: String,
        conversation: String,
        roleName: String,
        offset: Int,
        limit: Int,
    ): SourcePage {
        val messages = mutableListOf<Map<String, String>>()
        var rawCount = 0
        val withImage = hasColumn(db, "probe_message", "image_status")
        val sql = if (withImage) {
            "SELECT message_id, sender, sent_at, body, fingerprint, image_status FROM probe_message WHERE lane=? ORDER BY rowid LIMIT ? OFFSET ?"
        } else {
            "SELECT message_id, sender, sent_at, body, fingerprint FROM probe_message WHERE lane=? ORDER BY rowid LIMIT ? OFFSET ?"
        }
        db.rawQuery(sql, arrayOf(conversation, limit.toString(), offset.toString())).use { cursor ->
            while (cursor.moveToNext()) {
                rawCount += 1
                val image = if (withImage) cursor.getString(5) ?: "none" else "none"
                messages.add(
                    mapOf(
                        "role_id" to conversation,
                        "role_name" to roleName,
                        "message_id" to cursor.getString(0),
                        "sender" to cursor.getString(1),
                        "sent_at" to cursor.getString(2),
                        "text" to cursor.getString(3),
                        "image_status" to image,
                        "fingerprint" to cursor.getString(4),
                    ),
                )
            }
        }
        return SourcePage(rawCount, messages, emptyMap())
    }

    private fun hasColumn(db: SQLiteDatabase, table: String, column: String): Boolean {
        db.rawQuery("PRAGMA table_info($table)", null).use { cursor ->
            while (cursor.moveToNext()) {
                if (cursor.getString(1) == column) return true
            }
        }
        return false
    }
}
