package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase

/** EVE 的冷快照和 OpenIM 聊天表。其他软件不要走这个实现。 */
object EveSource : ChatSource {
    const val packageName = "com.tyrell.eve"
    val supportedVersions = mapOf(1655 to "1.6.2", 1704 to "1.7.1", 1737 to "1.7.2", 1780 to "1.8.0")
    override val appId = "eve"
    override val displayName = "EVE"
    override val scriptAsset = "capture_cold.sh"

    override fun readConversations(db: SQLiteDatabase): List<ConversationHead> {
        val names = linkedMapOf<String, String>()
        try {
            db.rawQuery("SELECT conversation_id, show_name FROM local_conversations", null).use { cursor ->
                while (cursor.moveToNext()) {
                    val id = cursor.getString(0)?.trim().orEmpty()
                    if (id.isEmpty()) continue
                    val shown = cursor.getString(1)?.trim().orEmpty()
                    names.putIfAbsent(id, if (shown.isEmpty()) "未命名聊天对象" else shown)
                }
            }
        } catch (_: Exception) {
        }
        db.rawQuery(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'chat_logs_%' ORDER BY name",
            null,
        ).use { cursor ->
            while (cursor.moveToNext()) {
                val table = cursor.getString(0) ?: continue
                val id = table.removePrefix("chat_logs_").trim()
                if (id.isEmpty()) continue
                names.putIfAbsent(id, "未命名聊天对象")
            }
        }
        enrichNames(db, names)
        return names.map { (id, name) ->
            val shown = if (name.isBlank() || name == id) "未命名聊天对象" else name
            val problem = if (safeRoleId(id)) "" else "这个聊天对象的编号暂时无法读取。"
            ConversationHead(id, shown, problem, messageCount(db, id))
        }
    }

    private fun messageCount(db: SQLiteDatabase, id: String): Int {
        if (!safeRoleId(id)) return 0
        return try {
            db.rawQuery("SELECT COUNT(*) FROM \"chat_logs_$id\"", null).use { cursor ->
                if (cursor.moveToFirst()) cursor.getInt(0) else 0
            }
        } catch (_: Exception) {
            0
        }
    }

    /** 显示名优先用会话里的名字，没有时再找备注或昵称。不读聊天正文。 */
    private fun enrichNames(db: SQLiteDatabase, names: MutableMap<String, String>) {
        val need = names.filterValues { it.isBlank() || it == "未命名聊天对象" }.keys
        if (need.isEmpty()) return
        val best = HashMap<String, Pair<Int, String>>()
        try {
            db.rawQuery("SELECT name FROM sqlite_master WHERE type='table'", null).use { cursor ->
                while (cursor.moveToNext()) {
                    val table = cursor.getString(0) ?: continue
                    if (!safeRoleId(table) || table.startsWith("chat_logs_")) continue
                    rememberNames(db, table, best)
                }
            }
        } catch (_: Exception) {
            return
        }
        for (id in need) {
            val keys = listOf(id, id.removePrefix("si_"), id.removePrefix("sg_")).map { it.trim() }.filter { it.isNotEmpty() }.distinct()
            val found = keys.firstNotNullOfOrNull { best[it] }
            if (found != null && found.second.isNotBlank()) names[id] = found.second
        }
    }

    private fun rememberNames(db: SQLiteDatabase, table: String, best: MutableMap<String, Pair<Int, String>>) {
        val columns = HashSet<String>()
        db.rawQuery("PRAGMA table_info(\"$table\")", null).use { cursor ->
            while (cursor.moveToNext()) {
                val column = cursor.getString(1) ?: continue
                if (safeRoleId(column)) columns.add(column)
            }
        }
        val idColumn = listOf("conversation_id", "friend_user_id", "user_id", "group_id").firstOrNull { it in columns } ?: return
        val nameColumn = listOf("remark", "nickname", "show_name", "name", "group_name").firstOrNull { it in columns } ?: return
        val rank = when (nameColumn) {
            "remark" -> 0
            "nickname" -> 1
            "show_name" -> 2
            "name" -> 3
            else -> 4
        }
        db.rawQuery("SELECT \"$idColumn\", \"$nameColumn\" FROM \"$table\"", null).use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getString(0)?.trim().orEmpty()
                val shown = cursor.getString(1)?.trim().orEmpty()
                if (id.isNotEmpty() && shown.isNotEmpty() && shown != id) {
                    val previous = best[id]
                    if (previous == null || rank < previous.first) best[id] = rank to shown
                }
            }
        }
    }

    private fun safeRoleId(id: String): Boolean {
        return id.isNotEmpty() && id.all { it.isLetterOrDigit() || it == '_' || it == '-' }
    }

    override fun readPage(db: SQLiteDatabase, account: String, conversation: String, roleName: String,
                           offset: Int, limit: Int): SourcePage {
        if (!safeRoleId(conversation)) {
            return SourcePage(0, emptyList(), mapOf("lane" to "bad_id"))
        }
        val messages = mutableListOf<Map<String, String>>()
        val anomalies = linkedMapOf<String, String>()
        var rawCount = 0
        db.rawQuery(
            """SELECT rowid, client_msg_id, server_msg_id, send_id, content, send_time FROM "chat_logs_$conversation" ORDER BY rowid LIMIT ? OFFSET ?""",
            arrayOf(limit.toString(), offset.toString()),
        ).use { message ->
            while (message.moveToNext()) {
                rawCount += 1
                val rowId = message.getLong(0)
                val client = message.getString(1)
                val serverId = message.getString(2)
                if (Protocol.missingStableId(client, serverId)) {
                    anomalies["row:$rowId"] = "missing_id"
                    continue
                }
                val parsed = Protocol.parseContent(message.getString(4))
                val id = Protocol.messageId(account, conversation, client, serverId)
                val sender = if (message.getString(3) == account) "me" else "companion"
                val sentAt = message.getLong(5).toString()
                messages.add(mapOf(
                    "role_id" to conversation,
                    "role_name" to roleName,
                    "message_id" to id,
                    "sender" to sender,
                    "sent_at" to sentAt,
                    "text" to parsed.first,
                    "image_status" to parsed.second,
                    "fingerprint" to Protocol.fingerprint(id, sender, sentAt, parsed.first, parsed.second),
                ))
            }
        }
        return SourcePage(rawCount, messages, anomalies)
    }
}
