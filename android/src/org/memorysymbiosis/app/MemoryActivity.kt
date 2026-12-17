package org.memorysymbiosis.app

import android.app.Activity
import android.graphics.BitmapFactory
import android.graphics.Color
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** 按聊天软件、账号和角色查看保存在手机上的时间线。 */
class MemoryActivity : Activity() {
    private var appId = ""
    private var account = ""
    private var role = ""
    private var beforeSent = ""
    private var beforeId = ""
    private var byName = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        appId = intent.getStringExtra("app").orEmpty()
        account = intent.getStringExtra("account").orEmpty()
        role = intent.getStringExtra("role").orEmpty()
        beforeSent = intent.getStringExtra("before_sent").orEmpty()
        beforeId = intent.getStringExtra("before_id").orEmpty()
        render()
    }

    override fun onBackPressed() {
        if (appId.isNotEmpty()) {
            appId = ""
            account = ""
            role = ""
            beforeSent = ""
            beforeId = ""
            byName = false
            render()
            return
        }
        super.onBackPressed()
    }

    private fun render() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#F4F8FC"))
            setPadding(36, 36, 36, 48)
        }
        root.addView(backButton(if (appId.isEmpty()) "← 返回" else "← 返回") {
            if (appId.isNotEmpty()) {
                appId = ""
                account = ""
                role = ""
                beforeSent = ""
                beforeId = ""
                byName = false
                render()
            } else {
                finish()
            }
        })
        val title = TextView(this).apply {
            text = "我的回忆"
            textSize = 22f
            setTextColor(Color.parseColor("#1F3A5F"))
            setPadding(0, 12, 0, 0)
        }
        root.addView(title)
        if (!LocalArchive.file(this).isFile) {
            root.addView(note("还没有保存过的回忆。先点一次保存新回忆。"))
            show(root)
            return
        }
        LocalArchive.open(this).use { archive ->
            if (appId.isEmpty()) {
                val cards = archive.lanes().filter { it.appId != "fixture-chat" }
                if (cards.isEmpty()) root.addView(note("还没有保存过的回忆。"))
                cards.groupBy { Triple(it.appId, it.accountId, it.roleName) }
                    .entries
                    .sortedByDescending { entry -> entry.value.sumOf { it.total } }
                    .forEach { (key, lanes) ->
                        root.addView(nameCard(key.first, key.second, key.third, lanes.sumOf { it.total }))
                    }
            } else {
                val page = archive.page(appId, account, role, beforeSent, beforeId, byName)
                val heading = page.messages.firstOrNull()?.roleName ?: "聊天"
                root.addView(note(LocalArchive.appLabel(appId)))
                root.addView(TextView(this).apply {
                    text = heading
                    textSize = 20f
                    setTextColor(Color.parseColor("#1F3A5F"))
                    setPadding(0, 12, 0, 12)
                })
                if (page.hasEarlier && page.messages.isNotEmpty()) {
                    val oldest = page.messages.first()
                    root.addView(link("加载更早的回忆") {
                        beforeSent = oldest.sentAt
                        beforeId = oldest.messageId
                        render()
                    })
                }
                if (page.messages.isEmpty()) root.addView(note("这条时间线里还没有聊天。"))
                page.messages.forEach { message -> root.addView(bubble(message, heading)) }
            }
        }
        show(root)
    }

    private fun nameCard(app: String, accountId: String, roleName: String, total: Int): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.WHITE)
            setPadding(36, 32, 36, 32)
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = 28
            layoutParams = params
        }
        box.addView(TextView(this).apply {
            text = roleName
            textSize = 20f
            setTextColor(Color.parseColor("#1F3A5F"))
        })
        box.addView(note("${LocalArchive.appLabel(app)} · 已保存 $total 条"))
        box.setOnClickListener {
            appId = app
            account = accountId
            role = roleName
            beforeSent = ""
            beforeId = ""
            byName = true
            render()
        }
        return box
    }

    private fun bubble(message: LocalArchive.SavedMessage, roleName: String): View {
        val mine = message.sender == "me"
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor(if (mine) "#E7F2FB" else "#FFFFFF"))
            setPadding(32, 28, 32, 28)
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = 20
            layoutParams = params
        }
        box.addView(TextView(this).apply {
            text = if (mine) "我" else roleName
            textSize = 13f
            setTextColor(Color.parseColor("#5D7894"))
        })
        if (message.text.isNotEmpty()) {
            box.addView(TextView(this).apply {
                text = message.text
                textSize = 16f
                setTextColor(Color.parseColor("#1F3A5F"))
                setPadding(0, 8, 0, 0)
            })
        }
        if (message.image == "shown" && message.imageBytes != null) {
            val bitmap = BitmapFactory.decodeByteArray(message.imageBytes, 0, message.imageBytes.size)
            if (bitmap != null) {
                box.addView(ImageView(this).apply {
                    setImageBitmap(bitmap)
                    adjustViewBounds = true
                    setPadding(0, 12, 0, 0)
                })
            } else {
                box.addView(note("这张图片当时没有保存下来。"))
            }
        } else if (message.image == "missing") {
            box.addView(note("这张图片当时没有保存下来。"))
        }
        if (message.revised) box.addView(note("这条后来有改过"))
        box.addView(TextView(this).apply {
            text = ChatExport.friendlyTime(message.sentAt)
            textSize = 12f
            setTextColor(Color.parseColor("#7D93A8"))
            setPadding(0, 8, 0, 0)
            contentDescription = message.sentAt
        })
        return box
    }

    private fun note(text: String) = TextView(this).apply {
        this.text = text
        textSize = 15f
        setTextColor(Color.parseColor("#5D7894"))
        setPadding(0, 10, 0, 0)
    }

    private fun backButton(label: String, action: () -> Unit) = TextView(this).apply {
        text = label
        textSize = 16f
        setTextColor(Color.parseColor("#2F6F9F"))
        setPadding(0, 8, 0, 16)
        setOnClickListener { action() }
    }

    private fun link(text: String, action: () -> Unit) = TextView(this).apply {
        this.text = text
        textSize = 16f
        setTextColor(Color.parseColor("#2F6F9F"))
        setPadding(0, 24, 0, 8)
        setOnClickListener { action() }
    }

    private fun show(root: LinearLayout) {
        root.layoutParams = ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        )
        setContentView(ScrollView(this).apply {
            setBackgroundColor(Color.parseColor("#F4F8FC"))
            addView(root)
        })
    }
}
