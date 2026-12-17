package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase

/** 一个聊天软件的读取方式。增量保存和回执不在这里。 */
interface ChatSource {
    val appId: String
    val displayName: String
    val scriptAsset: String
    fun readConversations(db: SQLiteDatabase): List<ConversationHead>
    fun readPage(db: SQLiteDatabase, account: String, conversation: String, roleName: String, offset: Int, limit: Int): SourcePage
}

data class ConversationHead(
    val id: String,
    val name: String,
    val problem: String = "",
    val sourceCount: Int = 0,
)

data class SourcePage(
    val rawCount: Int,
    val messages: List<Map<String, String>>,
    val anomalies: Map<String, String>,
)

/** 只列出已经实现的来源。没有列出的软件由界面写明暂不支持。 */
object SourceRegistry {
    val supported: List<ChatSource> = listOf(EveSource)
}
