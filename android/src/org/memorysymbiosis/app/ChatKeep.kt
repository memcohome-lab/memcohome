package org.memorysymbiosis.app

/** 导出时只按稳定消息编号去重。正文不像技术回执，也不据此删聊天。 */
object ChatKeep {
    fun skipReason(messageId: String, seen: MutableSet<String>): String? {
        if (messageId.isEmpty()) return null
        if (!seen.add(messageId)) return "同一稳定消息编号已经导出过，保留先出现的一条。"
        return null
    }
}
