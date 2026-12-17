package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase

/** 测试安装包里的虚构来源。正式包不会注册它。 */
object FixtureChatSource : ChatSource {
    override val appId = "fixture-chat"
    override val displayName = "虚构测试来源"
    override val scriptAsset = "capture_fixture.sh"

    override fun readConversations(db: SQLiteDatabase): List<ConversationHead> {
        val found = mutableListOf<ConversationHead>()
        db.rawQuery("SELECT conversation_id, show_name FROM conversations ORDER BY conversation_id", null).use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getString(0) ?: continue
                if (!id.all { it.isLetterOrDigit() || it == '_' || it == '-' }) continue
                found.add(ConversationHead(id, cursor.getString(1) ?: id))
            }
        }
        return found
    }

    override fun readPage(db: SQLiteDatabase, account: String, conversation: String, roleName: String,
                           offset: Int, limit: Int): SourcePage {
        val messages = mutableListOf<Map<String, String>>()
        val anomalies = linkedMapOf<String, String>()
        var rawCount = 0
        db.rawQuery(
            """SELECT rowid, client_id, server_id, sender, sent_at, body FROM messages
               WHERE conversation_id=? ORDER BY rowid LIMIT ? OFFSET ?""",
            arrayOf(conversation, limit.toString(), offset.toString()),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                rawCount += 1
                val rowId = cursor.getLong(0)
                val client = cursor.getString(1)
                val serverId = cursor.getString(2)
                if (Protocol.missingStableId(client, serverId)) {
                    anomalies["row:$rowId"] = "missing_id"
                    continue
                }
                val text = cursor.getString(5) ?: ""
                val parsed = Protocol.parseContent(text)
                val id = Protocol.messageId(account, conversation, client, serverId)
                val sender = cursor.getString(3) ?: "companion"
                val sentAt = cursor.getString(4) ?: ""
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
