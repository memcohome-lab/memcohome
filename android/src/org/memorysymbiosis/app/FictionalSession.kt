package org.memorysymbiosis.app

import android.view.View
import android.widget.TextView

/** 正式包的空入口。测试构建会用 android/test-only 里的同名文件换掉它。 */
object FictionalSession {
    fun onCreate(activity: MainActivity) = Unit

    fun homeNote(activity: MainActivity): TextView? = null

    fun moreButton(activity: MainActivity, status: TextView, controls: MutableList<View>): View? = null

    fun preparedSave(): Boolean = false

    fun listPrepared(activity: MainActivity): List<ConversationHead> = emptyList()

    fun savePrepared(activity: MainActivity, only: Set<String>): String = ""

    fun uploadPrepared(
        activity: MainActivity,
        server: String,
        token: String,
        only: Set<String>,
        onProgress: ((Int) -> Unit)?,
    ): String = "还没连接自己的服务器，请先交给 AI 配置"

    fun preparedAppId(): String = ""

    fun preparedAccount(): String = ""
}
