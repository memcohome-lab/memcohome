package org.memorysymbiosis.app

import android.app.Activity
import android.app.AlertDialog
import android.content.ContentValues
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.text.InputType
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

class MainActivity : Activity() {
    private enum class Place { HOME, MORE, EXPORT, SERVER, PICK, SYNC, BACKUP, RESULT, RESET }
    private enum class RoleUse { SAVE, EXPORT, SYNC }

    internal val running = AtomicBoolean(false)
    private val exportBusy = AtomicBoolean(false)
    private val exportRequest = 41
    private val importRequest = 42
    private val chatTxt = 43
    private val chatMd = 44
    private val chatJson = 45
    internal var statusLine: TextView? = null
    private var place = Place.HOME
    private var serverUrl = ""
    private var serverPassword = ""
    private var linkedUrl = ""
    private var linkedToken = ""
    private var linkEpoch = 0
    private var roleUse = RoleUse.SAVE
    private val chosen = LinkedHashSet<String>()
    private var exportAll = true
    private var exportApp = ""
    private var exportAccount = ""
    private var exportRole = ""
    private var exportWho = "全部聊天对象"
    private var exportLanes = listOf<Triple<String, String, String>>()
    private var lastExportUri: Uri? = null
    private var lastExportMime = "text/plain"
    private var lastExportRequest = 43
    private var resultFromExport = false
    private var listedCount = 0
    private var pendingNote: String? = null
    private var exportIncremental = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("memory", MODE_PRIVATE)
        val stored = SecretStore.load(this)
        val legacyUrl = prefs.getString("url", "") ?: ""
        val legacyToken = prefs.getString("token", "") ?: ""
        if (stored != null && stored.token.isEmpty() && legacyToken.isNotEmpty()) {
            if (SecretStore.save(this, legacyUrl, legacyToken)) {
                prefs.edit().remove("url").remove("token").apply()
            }
        }
        val shown = SecretStore.load(this)
        serverUrl = shown?.url ?: legacyUrl
        serverPassword = shown?.token ?: ""
        showHome()
        if (intent?.getBooleanExtra("oss_inspect", false) == true) {
            startInspect()
        }
        FictionalSession.onCreate(this)
    }

    internal fun openServerPage() {
        if (!ReleaseFlags.fictionalTools) return
        showServer()
    }

    internal fun openSyncRolesForCheck() {
        if (!ReleaseFlags.fictionalTools) return
        if (serverUrl.isBlank()) serverUrl = "http://127.0.0.1:8793"
        if (serverPassword.isBlank()) serverPassword = "已填写"
        showRoleList(RoleUse.SYNC)
    }

    override fun onBackPressed() {
        if (!goBack()) super.onBackPressed()
    }

    private fun goBack(): Boolean {
        when (place) {
            Place.HOME -> return false
            Place.RESULT -> if (resultFromExport) showRoleList(RoleUse.EXPORT) else showHome()
            Place.PICK, Place.RESET -> showHome()
            Place.SYNC -> showServer()
            Place.BACKUP -> showMore()
            Place.EXPORT, Place.MORE, Place.SERVER -> showHome()
        }
        return true
    }
    private fun showHome() {
        place = Place.HOME
        val root = column()
        root.addView(heading("记忆共生 开源版"))
        FictionalSession.homeNote(this)?.let { root.addView(it) }
        root.addView(note("平时聊完退出聊天软件，再点『保存新回忆』；想把聊天文件拿走，再点『导出聊天记录』。"))
        root.addView(note("平时聊天保存在这台手机上。"))
        val status = note("准备好了就可以保存。")
        statusLine = status
        val saveLocal = actionButton("保存新回忆")
        val exportChat = actionButton("导出聊天记录")
        val resetLocal = actionButton("重置记忆")
        val server = actionButton("保存到我的服务器", "#D96C93")
        val resetServer = actionButton("重置记忆", "#D96C93")
        saveLocal.setOnClickListener { showRoleList(RoleUse.SAVE) }
        exportChat.setOnClickListener { showRoleList(RoleUse.EXPORT) }
        resetLocal.setOnClickListener { showReset(true) }
        server.setOnClickListener { showServer() }
        resetServer.setOnClickListener { showReset(false) }
        root.addView(status)
        listOf(saveLocal, exportChat, resetLocal, server, resetServer).forEach { button ->
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = 18
            button.layoutParams = params
            root.addView(button)
        }
        root.addView(note("上面三个蓝色按钮只管这台手机。下面两个粉色按钮才连你的服务器。"))
        root.addView(choice("更多") { showMore() })
        root.addView(note(supportedLabel()))
        show(root)
    }

    private fun showMore() {
        place = Place.MORE
        val root = column()
        root.addView(backButton { showHome() })
        root.addView(heading("更多"))
        val status = note("这些步骤不常用。")
        statusLine = status
        root.addView(status)
        root.addView(choice("备份与恢复") { showBackup() })
        root.addView(note("换手机或重装时用。平时看聊天，请点首页的「导出聊天记录」。"))
        val check = actionButton("只检查读取，不上传")
        val controls = mutableListOf<View>(check)
        val fictional = FictionalSession.moreButton(this, status, controls)
        check.setOnClickListener { startInspect() }
        root.addView(check)
        fictional?.let { root.addView(it) }
        show(root)
    }

    private fun showBackup() {
        place = Place.BACKUP
        val root = column()
        root.addView(backButton { showMore() })
        root.addView(heading("备份与恢复"))
        val status = note("换手机或重装时，用这里的完整备份。它不是用来每天看聊天的。平时要拿走聊天文字，请点首页的「导出聊天记录」。")
        statusLine = status
        val exportBackup = actionButton("导出完整备份")
        val restore = actionButton("从备份恢复")
        exportBackup.setOnClickListener { confirmZip(status) }
        restore.setOnClickListener {
            startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = "application/zip"
            }, importRequest)
        }
        listOf<View>(status, exportBackup, restore).forEach { root.addView(it) }
        show(root)
    }

    private fun showRoleList(use: RoleUse) {
        roleUse = use
        place = when (use) {
            RoleUse.SAVE -> Place.PICK
            RoleUse.SYNC -> Place.SYNC
            RoleUse.EXPORT -> Place.EXPORT
        }
        val root = column()
        root.addView(backButton { if (use == RoleUse.SYNC) showServer() else showHome() })
        root.addView(heading(roleTitle(use)))
        root.addView(note("可以勾选一个、多个或全部。没有勾选的不会被清掉。"))
        val status = note(if (use == RoleUse.EXPORT) "正在列出已经保存的聊天对象。" else "正在读取聊天对象。")
        statusLine = status
        root.addView(status)
        show(root)
        if (use == RoleUse.EXPORT) {
            renderRoles(savedRoleChoices())
            return
        }
        if ((use == RoleUse.SAVE || use == RoleUse.SYNC) && FictionalSession.preparedSave()) {
            renderRoles(collectRoles(FictionalSession.listPrepared(this), FictionalSession.preparedAppId(), FictionalSession.preparedAccount(), null))
            return
        }
        val source = SourceRegistry.supported.firstOrNull()
        if (source == null) {
            status.text = "暂不支持"
            return
        }
        if (!running.compareAndSet(false, true)) {
            status.text = "正在保存，请稍等。"
            return
        }
        val expected = place
        Thread {
            val listing = try {
                PhoneSync(this).listOnPhone(source)
            } catch (_: Exception) {
                RoleListing("这次没有读出聊天对象。已经保存的回忆还在。", "", emptyList())
            }
            runOnUiThread {
                running.set(false)
                if (place != expected) return@runOnUiThread
                renderRoles(collectRoles(listing.heads, source.appId, listing.account, listing.error))
            }
        }.start()
    }

    private fun roleTitle(use: RoleUse): String {
        return when (use) {
            RoleUse.SAVE -> "选择要保存的聊天对象"
            RoleUse.SYNC -> "选择要上传的聊天对象"
            RoleUse.EXPORT -> "选择要导出的聊天对象"
        }
    }

    private fun showReset(local: Boolean) {
        place = Place.RESET
        val rows = savedRoleChoices()
        val root = column()
        root.addView(backButton { showHome() })
        root.addView(heading("重置记忆"))
        root.addView(note(if (local) {
            "点一个角色，就清掉手机上这个角色已经保存的聊天。聊天软件里的原话还在。清掉后可以重新保存，再导出到下载内容。"
        } else {
            "点一个角色，就清掉服务器上这个角色的聊天。手机上这份还在。清掉后可以重新同步。"
        }))
        val carried = pendingNote
        pendingNote = null
        val status = note(carried ?: if (rows.isEmpty()) "还没有保存在手机上的回忆。" else "点下面的角色名字。")
        statusLine = status
        root.addView(status)
        if (!local && (serverUrl.isBlank() || serverPassword.isBlank())) {
            status.text = "请先点粉色的「保存到我的服务器」，记住地址和口令。"
            show(root)
            return
        }
        val color = if (local) "#2F6F9F" else "#D96C93"
        rows.forEach { row ->
            val button = actionButton(row.name + "\n已保存 ${row.saved} 条", color)
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = 18
            button.layoutParams = params
            button.setOnClickListener { confirmReset(row, local, status) }
            root.addView(button)
        }
        show(root)
    }

    private fun confirmReset(row: RoleChoice, local: Boolean, status: TextView) {
        val message = if (local) {
            "将清掉手机上「${row.name}」已经保存的 ${row.saved} 条。聊天软件里的原话还在。下次保存会重新保存，然后可以再导出。"
        } else {
            "将清掉服务器上「${row.name}」的聊天。手机上这份还在。下次同步会重新上传。"
        }
        AlertDialog.Builder(this)
            .setTitle("重置 ${row.name}")
            .setMessage(message)
            .setNegativeButton("先不重置", null)
            .setPositiveButton("确认重置") { _, _ ->
                if (local) resetLocal(row) else resetServer(row, status)
            }
            .show()
    }

    private fun resetLocal(row: RoleChoice) {
        if (!running.compareAndSet(false, true)) {
            statusLine?.text = "正在处理，请稍等。"
            return
        }
        statusLine?.text = "正在重置 ${row.name}。"
        val lanes = row.roleIds.map { Triple(row.appId, row.accountId, it) }
        Thread {
            val text = try {
                val removed = LocalArchive.open(this).use { it.forget(lanes) }
                val keys = lanes.map { it.first + "\n" + it.second + "\n" + it.third }.toSet()
                ProgressFile.forgetLanes(File(filesDir, "sync-progress.json"), keys, "phone-local")
                ExportSeen.forget(this, lanes)
                "已经重置 ${row.name}。清掉了 $removed 条。聊天软件里的原话还在。下次导出会重新导出全部。"
            } catch (_: Exception) {
                "这次没有重置。已经保存的回忆还在。"
            }
            runOnUiThread {
                running.set(false)
                pendingNote = text
                if (place == Place.RESET) showReset(true)
            }
        }.start()
    }

    private fun resetServer(row: RoleChoice, status: TextView) {
        if (!running.compareAndSet(false, true)) {
            status.text = "正在处理，请稍等。"
            return
        }
        status.text = "正在重置服务器上的 ${row.name}。"
        val server = serverUrl
        val password = serverPassword
        val lanes = row.roleIds.map { Triple(row.appId, row.accountId, it) }
        Thread {
            val text = try {
                PhoneSync(this).forgetOnServer(server, password, lanes)
            } catch (_: Exception) {
                "这次没有重置。服务器和手机上的回忆都还在。"
            }
            runOnUiThread {
                running.set(false)
                pendingNote = text
                if (place == Place.RESET) showReset(false) else status.text = text
            }
        }.start()
    }

    private fun showServer() {
        place = Place.SERVER
        linkEpoch += 1
        val epoch = linkEpoch
        linkedUrl = ""
        linkedToken = ""
        val root = column()
        root.addView(backButton { showHome() })
        root.addView(heading("保存到我的服务器"))
        root.addView(note("先让 AI 帮你把服务器配好。配好后填写地址和口令，再勾选聊天对象并确认上传。网页上同一个名字是一条时间线。"))
        val url = EditText(this).apply {
            hint = "你的服务器地址"
            setText(serverUrl)
            textSize = 15f
        }
        val token = EditText(this).apply {
            hint = "连接口令"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setText(serverPassword)
            textSize = 15f
        }
        val status = note("还没连接自己的服务器，请先交给 AI 配置")
        statusLine = status
        val save = actionButton("连接服务器")
        val sync = actionButton("同步新回忆")
        val open = actionButton("打开网页查看")
        val controls = listOf(save, sync, open)
        save.setOnClickListener {
            serverUrl = url.text.toString().trim()
            serverPassword = token.text.toString().trim()
            rememberLink(status, controls, persist = true, andThen = null)
        }
        sync.setOnClickListener {
            serverUrl = url.text.toString().trim()
            serverPassword = token.text.toString().trim()
            if (!serverReady()) {
                status.text = "还没连接自己的服务器，请先交给 AI 配置"
                return@setOnClickListener
            }
            if (!linkMatches()) {
                rememberLink(status, controls, persist = true) { showRoleList(RoleUse.SYNC) }
                return@setOnClickListener
            }
            showRoleList(RoleUse.SYNC)
        }
        open.setOnClickListener {
            serverUrl = url.text.toString().trim()
            openWeb(status)
        }
        listOf<View>(url, token, save, sync, open, status).forEach { root.addView(it) }
        show(root)
        if (serverReady()) {
            rememberLink(status, controls, persist = false, andThen = null, epoch = epoch)
        }
    }

    private fun rememberLink(status: TextView, controls: List<View>, persist: Boolean, epoch: Int = linkEpoch, andThen: (() -> Unit)?) {
        if (!running.compareAndSet(false, true)) {
            status.text = "正在保存，请稍等。"
            if (!persist && andThen == null) {
                status.postDelayed({
                    if (epoch == linkEpoch && place == Place.SERVER) {
                        rememberLink(status, controls, persist, epoch, andThen)
                    }
                }, 250)
            }
            return
        }
        controls.forEach { it.isEnabled = false }
        status.text = "正在保存，请稍等。"
        val typedUrl = serverUrl
        val typedToken = serverPassword
        Thread {
            var problem: String? = null
            var saved = !persist
            try {
                problem = PhoneSync(this).confirmLink(typedUrl, typedToken)
                if (problem == null && persist) {
                    saved = SecretStore.save(this, typedUrl, typedToken)
                    if (saved) {
                        getSharedPreferences("memory", MODE_PRIVATE).edit().remove("url").remove("token").apply()
                    }
                }
            } catch (_: Exception) {
                problem = Protocol.userResult("failed", 0, 0, false)
                saved = false
            }
            val failure = problem
            val kept = saved
            runOnUiThread {
                running.set(false)
                controls.forEach { it.isEnabled = true }
                if (epoch != linkEpoch) return@runOnUiThread
                if (place != Place.SERVER && place != Place.SYNC) return@runOnUiThread
                if (failure == null && kept) {
                    linkedUrl = typedUrl
                    linkedToken = typedToken
                    status.text = if (persist) {
                        "已连接。服务器已经记住。下次不用再填。"
                    } else {
                        "已连接。勾选聊天对象后点确认上传。完成后点「打开网页查看」。"
                    }
                    andThen?.invoke()
                } else if (failure == null) {
                    linkedUrl = ""
                    linkedToken = ""
                    status.text = "口令没有安全保存。请再试一次。已经保存的回忆还在。"
                } else {
                    linkedUrl = ""
                    linkedToken = ""
                    status.text = failure
                }
            }
        }.start()
    }

    private fun confirmSaveLocal(status: TextView, controls: List<View>) {
        val source = SourceRegistry.supported.firstOrNull()
        if (!FictionalSession.preparedSave() && source == null) {
            status.text = "暂不支持"
            return
        }
        val only = selectedRoleIds()
        if (only.isEmpty()) {
            status.text = "请先勾选要保存的聊天对象。"
            return
        }
        if (running.get()) {
            status.text = "正在保存，请稍等。"
            return
        }
        val message = if (FictionalSession.preparedSave()) {
            "将把勾选的聊天保存在这台手机上。不会上传。"
        } else {
            "将读取${source?.displayName}里勾选的聊天，并只保存在这台手机上。不会上传。请先退出${source?.displayName}。"
        }
        AlertDialog.Builder(this)
            .setTitle("保存新回忆")
            .setMessage(message)
            .setNegativeButton("先不保存", null)
            .setPositiveButton("开始保存") { _, _ ->
                if (!running.compareAndSet(false, true)) {
                    status.text = "正在保存，请稍等。"
                    return@setPositiveButton
                }
                controls.forEach { it.isEnabled = false }
                status.text = "正在保存，已完成 0%"
                Thread {
                    val text = try {
                        if (FictionalSession.preparedSave()) {
                            FictionalSession.savePrepared(this, only)
                        } else {
                            PhoneSync(this).saveOnPhone(source!!, only) { pct ->
                                runOnUiThread { status.text = "正在保存，已完成 $pct%" }
                            }
                        }
                    } catch (_: Exception) {
                        Protocol.userResult("failed", 0, 0, false)
                    }
                    runOnUiThread {
                        running.set(false)
                        controls.forEach { it.isEnabled = true }
                        pendingNote = plainSave(text)
                        if (place == Place.PICK) showRoleList(RoleUse.SAVE) else status.text = pendingNote.also { pendingNote = null }
                    }
                }.start()
            }
            .show()
    }

    private fun serverReady(): Boolean = serverUrl.isNotBlank() && serverPassword.isNotBlank()

    private fun linkMatches(): Boolean {
        return serverUrl.isNotBlank() && serverUrl == linkedUrl && serverPassword == linkedToken
    }

    private fun serverOutcome(text: String): String {
        val blocked = listOf("没有保存成功", "没有连上", "没有接受", "无法识别", "先暂停", "请先", "还没连接", "暂不支持", "空间不够", "进度损坏")
        if (blocked.any { it in text }) return text
        return text + "\n看网页：点「打开网页查看」，用连接口令登录。同一个名字是一条时间线。"
    }

    private fun confirmSync(status: TextView, controls: List<View>) {
        val fictional = FictionalSession.preparedSave()
        val source = SourceRegistry.supported.firstOrNull()
        if (!fictional && source == null) {
            status.text = "暂不支持"
            return
        }
        val only = selectedRoleIds()
        if (only.isEmpty()) {
            status.text = "请先勾选要上传的聊天对象。"
            return
        }
        if (!linkMatches()) {
            status.text = "还没连接自己的服务器，请先交给 AI 配置"
            return
        }
        if (running.get()) {
            status.text = "正在保存，请稍等。"
            return
        }
        val ask = if (fictional) {
            "将把勾选的虚构聊天按服务器格式上传。不会读取其他聊天软件。"
        } else {
            "将读取${source!!.displayName}里勾选的聊天，并按服务器格式增量上传。网页上同一个名字会排成一条时间线。请先退出${source.displayName}。"
        }
        AlertDialog.Builder(this)
            .setTitle("同步新回忆")
            .setMessage(ask)
            .setNegativeButton("先不上传", null)
            .setPositiveButton("确认上传") { _, _ ->
                if (!running.compareAndSet(false, true)) {
                    status.text = "正在保存，请稍等。"
                    return@setPositiveButton
                }
                controls.forEach { it.isEnabled = false }
                status.text = "正在保存，请稍等。"
                val server = serverUrl
                val password = serverPassword
                val epoch = linkEpoch
                Thread {
                    var problem: String? = null
                    var spoken = ""
                    try {
                        problem = PhoneSync(this).confirmLink(server, password)
                        if (problem == null) {
                            runOnUiThread { status.text = "正在上传，已完成 0%" }
                            spoken = if (fictional) {
                                FictionalSession.uploadPrepared(this, server, password, only) { pct ->
                                    runOnUiThread { status.text = "正在上传，已完成 $pct%" }
                                }
                            } else {
                                PhoneSync(this).sync(server, password, source!!, only) { pct ->
                                    runOnUiThread { status.text = "正在上传，已完成 $pct%" }
                                }
                            }
                        }
                    } catch (_: Exception) {
                        problem = Protocol.userResult("failed", 0, 0, false)
                    } finally {
                        val failure = problem
                        val uploaded = spoken
                        runOnUiThread {
                            running.set(false)
                            controls.forEach { it.isEnabled = true }
                            if (epoch != linkEpoch) return@runOnUiThread
                            if (failure != null) {
                                linkedUrl = ""
                                linkedToken = ""
                                pendingNote = failure
                            } else {
                                linkedUrl = server
                                linkedToken = password
                                pendingNote = serverOutcome(uploaded)
                            }
                            if (place == Place.SYNC) showRoleList(RoleUse.SYNC) else status.text = pendingNote.also { pendingNote = null }
                        }
                    }
                }.start()
            }
            .show()
    }

    private fun startInspect() {
        val source = SourceRegistry.supported.firstOrNull()
        val status = statusLine
        if (source == null) {
            status?.text = "暂不支持"
            return
        }
        if (!running.compareAndSet(false, true)) {
            status?.text = "正在检查，请稍等。"
            return
        }
        status?.text = "正在检查 ROOT 和读取。这一步不上传。"
        Thread {
            val text = try {
                PhoneSync(this).inspect(source)
            } catch (_: Exception) {
                "检查没有完成。没有上传，也没有改聊天软件的数据库。"
            }
            runOnUiThread {
                statusLine?.text = text
                running.set(false)
            }
        }.start()
    }

    private fun confirmZip(status: TextView) {
        if (!File(filesDir, "local-archive.sqlite").isFile) {
            status.text = "还没有保存在手机上的回忆。"
            return
        }
        AlertDialog.Builder(this)
            .setTitle("导出完整备份")
            .setMessage("这个文件里有私人聊天，也可能有图片。你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。")
            .setNegativeButton("先不导出", null)
            .setPositiveButton("继续导出") { _, _ ->
                startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "application/zip"
                    putExtra(Intent.EXTRA_TITLE, "记忆共生备份.zip")
                }, exportRequest)
            }
            .show()
    }

    private fun confirmChat(mime: String, filename: String, request: Int) {
        if (!File(filesDir, "local-archive.sqlite").isFile) {
            statusLine?.text = "还没有保存在手机上的回忆。"
            return
        }
        val picked = selectedLanes()
        if (picked.isEmpty()) {
            statusLine?.text = "请先勾选要导出的聊天对象。"
            return
        }
        exportAll = listedCount > 0 && picked.size == listedCount
        exportLanes = picked
        exportApp = picked.first().first
        exportAccount = picked.first().second
        exportRole = picked.first().third
        exportWho = selectedNames()
        lastExportMime = mime
        lastExportRequest = request
        exportIncremental = ExportSeen.hasAny(this, picked)
        val title = if (exportIncremental) "导出新增" else "导出聊天记录"
        val message = if (exportIncremental) {
            "导出新增。这次只写上次导出之后新出现的聊天。已经导出过的不会再写进文件。文件会直接放进「下载内容」。不会上传到服务器。"
        } else {
            "这个文件里有私人聊天。这是第一次导出，会写出已保存的全部。文件会直接放进「下载内容」。你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。不会上传到服务器。"
        }
        val kind = when (request) {
            chatMd -> "md"
            chatJson -> "json"
            else -> "txt"
        }
        val nameInput = EditText(this).apply {
            setText(downloadName(kind))
            setSelection(text.length)
            hint = "文件名，可以自己改"
            isSingleLine = true
        }
        AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message + "\n\n文件名可以改。")
            .setView(nameInput)
            .setNegativeButton("先不导出", null)
            .setPositiveButton(if (exportIncremental) "导出新增" else "继续导出") { _, _ ->
                if (!exportBusy.compareAndSet(false, true)) {
                    statusLine?.text = "正在整理上一份导出，请稍等。"
                    return@setPositiveButton
                }
                val uri = insertDownload(fileNameFrom(nameInput.text?.toString().orEmpty(), kind), mime)
                if (uri == null) {
                    exportBusy.set(false)
                    statusLine?.text = "这次没有导出。没法写到下载内容，手机上的回忆还在。"
                    return@setPositiveButton
                }
                beginChatExport(uri, kind, removeIfFailed = true)
            }
            .show()
    }

    private fun openWeb(status: TextView) {
        val raw = serverUrl.trim()
        val local = raw.startsWith("http://127.0.0.1") || raw.startsWith("http://localhost") || raw.startsWith("http://[::1]")
        if (!raw.startsWith("https://") && !local) {
            status.text = "请先填写你自己的服务器地址。远程地址要用 https。"
            return
        }
        if (raw.contains("token=") || raw.contains("password=")) {
            status.text = "地址里不能带口令。"
            return
        }
        val page = if (raw.endsWith("/")) raw else "$raw/"
        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(page)))
        status.text = "已经打开网页。登录后保持页面，新的聊天会自动出现。"
    }

    private fun column(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundColor(Color.parseColor("#F4F8FC"))
        setPadding(36, 36, 36, 36)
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

    private fun heading(text: String) = TextView(this).apply {
        this.text = text
        textSize = 22f
        setTextColor(Color.parseColor("#1F3A5F"))
    }

    private fun note(text: String) = TextView(this).apply {
        this.text = text
        textSize = 15f
        setTextColor(Color.parseColor("#5D7894"))
        setPadding(0, 12, 0, 12)
    }

    private fun backButton(action: () -> Unit) = Button(this).apply {
        text = "← 返回"
        textSize = 16f
        isAllCaps = false
        setTextColor(Color.parseColor("#2F6F9F"))
        background = GradientDrawable().apply {
            cornerRadius = 24f
            setColor(Color.parseColor("#E7F2FB"))
        }
        setOnClickListener { action() }
    }

    private fun choice(label: String, action: () -> Unit) = TextView(this).apply {
        text = label
        textSize = 16f
        setTextColor(Color.parseColor("#2F6F9F"))
        setPadding(0, 14, 0, 14)
        setOnClickListener { action() }
    }


    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val exporting = requestCode == exportRequest || requestCode == chatTxt || requestCode == chatMd || requestCode == chatJson
        if (exporting && (resultCode != RESULT_OK || data?.data == null)) {
            statusLine?.text = "这次没有导出。手机上的回忆还在。"
            return
        }
        val uri = data?.data ?: return
        if (resultCode != RESULT_OK) return
        if (requestCode == chatTxt || requestCode == chatMd || requestCode == chatJson) {
            if (!exportBusy.compareAndSet(false, true)) {
                statusLine?.text = "正在整理上一份导出，请稍等。"
                return
            }
            val kind = when (requestCode) {
                chatMd -> "md"
                chatJson -> "json"
                else -> "txt"
            }
            beginChatExport(uri, kind, removeIfFailed = false)
            return
        }
        if (requestCode == exportRequest) {
            if (!exportBusy.compareAndSet(false, true)) {
                statusLine?.text = "正在整理上一份导出，请稍等。"
                return
            }
            statusLine?.text = "正在整理完整备份。"
            Thread {
                val text = try {
                    val output = contentResolver.openOutputStream(uri)
                    if (output == null) {
                        "这次没有导出。手机上的回忆还在。"
                    } else {
                        output.use { LocalArchive.exportTo(this, it) }
                        "完整备份已导出。里面有私人聊天，也可能有图片。你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。"
                    }
                } catch (_: Exception) {
                    "这次没有导出。手机上的回忆还在。"
                }
                runOnUiThread {
                    exportBusy.set(false)
                    statusLine?.text = text
                }
            }.start()
            return
        }
        if (requestCode == importRequest) {
            AlertDialog.Builder(this)
                .setTitle("从备份恢复")
                .setMessage("将用你选中的备份替换这台手机上现在的档案。请确认这是你要找回的那一份。")
                .setNegativeButton("取消") { _, _ ->
                    statusLine?.text = "已取消。手机上原来的回忆还在。"
                }
                .setPositiveButton("确认恢复") { _, _ -> restoreChosen(uri) }
                .show()
        }
    }

    private fun beginChatExport(uri: Uri, kind: String, removeIfFailed: Boolean) {
        val app = exportApp
        val account = exportAccount
        val role = exportRole
        val all = exportAll
        val lanes = exportLanes
        val who = exportWho
        statusLine?.text = if (exportIncremental) "正在导出新增，已完成 0%" else "正在整理，已完成 0%"
        Thread {
            val part = File(cacheDir, "chat-export.part")
            var lastPct = -1
            val text = try {
                val already = if (exportIncremental) ExportSeen.load(this, lanes) else emptySet()
                val written = HashSet<String>()
                val result = part.outputStream().use { staged ->
                    LocalArchive.open(this).use { archive ->
                        val total = archive.countForExport(all, if (all) null else lanes)
                        val expected = if (exportIncremental) (total - already.size).coerceAtLeast(0) else total
                        archive.exportChat(staged, kind, app, account, role, all, { count ->
                            val pct = if (expected > 0) ((count * 100L) / expected).toInt().coerceIn(0, 99) else 0
                            if (pct == lastPct) return@exportChat
                            lastPct = pct
                            val line = if (exportIncremental) "正在导出新增，已完成 $pct%" else "正在整理，已完成 $pct%"
                            runOnUiThread { statusLine?.text = line }
                        }, null, if (all) null else lanes, already, written)
                    }
                }
                if (result.messages <= 0 || result.bytes <= 0L || !part.isFile || part.length() <= 0L) {
                    if (removeIfFailed) abandonDownload(uri)
                    "这次没有导出。没有写出聊天，手机上的回忆还在。"
                } else if (!copyOut(uri, part)) {
                    if (removeIfFailed) abandonDownload(uri)
                    "这次没有导出。手机上的回忆还在。"
                } else if (removeIfFailed && !finishDownload(uri)) {
                    abandonDownload(uri)
                    "这次没有导出。没法写到下载内容，手机上的回忆还在。"
                } else {
                    val stored = storedSize(uri)
                    if (stored == 0L) {
                        if (removeIfFailed) abandonDownload(uri)
                        "这次没有导出。文件是空的，手机上的回忆还在。"
                    } else if (stored < 0L) {
                        if (removeIfFailed) abandonDownload(uri)
                        "这次没有导出。没法确认文件已经写好，手机上的回忆还在。"
                    } else {
                        try {
                            ExportSeen.add(this, written)
                        } catch (_: Exception) {
                        }
                        val extra = if (result.skippedDuplicate > 0) "同一编号的重复记录已保留先出现的一条。" else ""
                        val placeName = folderLabel(uri)
                        val fileName = displayName(uri)
                        val head = if (exportIncremental) "导出新增 ${result.messages} 条" else "已导出 $who 的 ${result.messages} 条聊天"
                        "$head\n文件名：$fileName\n保存到：$placeName\n$extra"
                    }
                }
            } catch (error: Exception) {
                if (removeIfFailed) abandonDownload(uri)
                if (exportIncremental && error is IllegalStateException && error.message == "EMPTY") {
                    "没有新增。上次导出的还在。"
                } else {
                    "这次没有导出。手机上的回忆还在。"
                }
            } finally {
                part.delete()
            }
            runOnUiThread {
                exportBusy.set(false)
                if (text.startsWith("已导出") || text.startsWith("导出新增")) {
                    showExportDone(uri, text)
                } else {
                    statusLine?.text = text
                }
            }
        }.start()
    }

    private fun downloadName(kind: String): String {
        val ext = when (kind) {
            "md" -> "md"
            "json" -> "json"
            else -> "txt"
        }
        val who = exportWho.trim()
        val single = who.isNotEmpty() && who != "全部聊天对象" && who != "勾选的聊天对象" && !who.contains("、")
        val safe = if (!single) "" else who.filter { ch ->
            ch !in "\\/:*?\"<>|\n\r"
        }.trim().take(40)
        val stem = if (safe.isEmpty()) "记忆共生聊天记录" else "记忆共生聊天记录-$safe"
        return if (exportIncremental) "$stem-新增.$ext" else "$stem.$ext"
    }

    private fun fileNameFrom(raw: String, kind: String): String {
        val ext = when (kind) {
            "md" -> "md"
            "json" -> "json"
            else -> "txt"
        }
        var name = raw.trim().replace("\n", "").filter { it !in "\\/:*?\"<>|" }
        if (name.isEmpty()) return downloadName(kind)
        val lower = name.lowercase()
        if (!lower.endsWith(".$ext")) {
            val dot = name.lastIndexOf('.')
            if (dot > 0) name = name.substring(0, dot)
            name = "$name.$ext"
        }
        return name.take(80)
    }

    private fun insertDownload(name: String, mime: String): Uri? {
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/")
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        return try {
            contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        } catch (_: Exception) {
            null
        }
    }

    private fun finishDownload(uri: Uri): Boolean {
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.IS_PENDING, 0)
        }
        return try {
            contentResolver.update(uri, values, null, null) > 0
        } catch (_: Exception) {
            false
        }
    }

    private fun abandonDownload(uri: Uri) {
        try {
            contentResolver.delete(uri, null, null)
        } catch (_: Exception) {
        }
    }

    private fun copyOut(uri: Uri, from: File): Boolean {
        val output = contentResolver.openOutputStream(uri) ?: return false
        output.use { staged -> from.inputStream().use { it.copyTo(staged) } }
        return true
    }

    private fun restoreChosen(uri: Uri) {
        val input = contentResolver.openInputStream(uri) ?: return run {
            statusLine?.text = "这份备份无法恢复。手机上原来的回忆还在。"
        }
        val text = try {
            input.use { LocalArchive.restoreFrom(this, it) }
            "备份已恢复。下次只会保存新的和改过的。"
        } catch (_: Exception) {
            "这份备份无法恢复。手机上原来的回忆还在。"
        }
        statusLine?.text = text
    }

    private fun renderRoles(rows: List<RoleChoice>) {
        val use = roleUse
        val root = column()
        root.addView(backButton { if (use == RoleUse.SYNC) showServer() else showHome() })
        root.addView(heading(roleTitle(use)))
        root.addView(note("可以勾选一个、多个或全部。没有勾选的不会被清掉。"))
        root.addView(note(when (use) {
            RoleUse.SYNC -> "同一个名字只列一次。确认后按服务器格式增量上传。网页上这个名字是一条时间线，原文和时间直接显示。"
            else -> "同一个名字只列一次。前面是聊天软件里的条数，后面是已经保存在手机上的条数。"
        }))
        val carried = pendingNote
        pendingNote = null
        val status = note(carried ?: if (rows.isEmpty()) "没有读到聊天对象。" else "已列出 ${rows.size} 个聊天对象。")
        statusLine = status
        root.addView(status)
        val problem = rows.firstOrNull { it.readError.isNotEmpty() }?.readError.orEmpty()
        if (problem.isNotEmpty()) root.addView(note(problem))
        if (rows.isEmpty()) {
            if (use == RoleUse.EXPORT) status.text = "还没有保存在手机上的回忆。先保存，再导出 TXT。"
            show(root)
            return
        }
        chosen.clear()
        listedCount = rows.count { it.problem.isEmpty() }
        val boxes = ArrayList<CheckBox>()
        rows.forEach { row ->
            val box = CheckBox(this).apply {
                val mark = when {
                    row.problem.isNotEmpty() -> row.problem
                    use == RoleUse.SYNC && row.sourceCount > 0 -> "聊天里 ${row.sourceCount} 条"
                    use == RoleUse.SYNC -> "尚未读取到条数"
                    row.sourceCount > row.saved && row.saved > 0 -> "聊天里 ${row.sourceCount} 条 · 已保存 ${row.saved} 条"
                    row.sourceCount > 0 && row.saved == 0 -> "聊天里 ${row.sourceCount} 条 · 尚未保存"
                    row.saved > 0 -> "已保存 ${row.saved} 条"
                    else -> "尚未保存"
                }
                text = row.name + " · " + mark
                textSize = 16f
                setTextColor(Color.parseColor("#1F3A5F"))
                isEnabled = row.problem.isEmpty()
                isChecked = row.problem.isEmpty()
                if (isChecked) chosen.addAll(row.keys())
                setOnClickListener {
                    if (isChecked) chosen.addAll(row.keys()) else row.keys().forEach { chosen.remove(it) }
                }
            }
            boxes.add(box)
            root.addView(box)
        }
        root.addView(choice("全选") {
            boxes.forEach { box ->
                if (box.isEnabled) {
                    box.isChecked = true
                    val row = rows[boxes.indexOf(box)]
                    chosen.addAll(row.keys())
                }
            }
            status.text = if (use == RoleUse.SYNC) "已勾选全部可以上传的聊天对象。" else "已勾选全部可以保存的聊天对象。"
        })
        if (use == RoleUse.SAVE) {
            val save = actionButton("开始保存")
            save.setOnClickListener { confirmSaveLocal(status, listOf(save)) }
            root.addView(save)
        } else if (use == RoleUse.SYNC) {
            val upload = actionButton("确认上传", "#D96C93")
            upload.setOnClickListener { confirmSync(status, listOf(upload)) }
            root.addView(upload)
        } else {
            root.addView(note("三个格式放在一起。第一次导出全部，之后再导出会提示「导出新增」。文件放进「下载内容」。"))
            val formats = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
            }
            listOf(
                Triple("TXT", "text/plain", chatTxt),
                Triple("MD", "text/markdown", chatMd),
                Triple("JSON", "application/json", chatJson),
            ).forEach { (label, mime, request) ->
                val button = actionButton(label)
                val params = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                params.marginEnd = 12
                button.layoutParams = params
                button.setOnClickListener { confirmChat(mime, "记忆共生聊天记录.$label", request) }
                formats.addView(button)
            }
            val rowParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            rowParams.topMargin = 12
            formats.layoutParams = rowParams
            root.addView(formats)
        }
        show(root)
    }

    private fun collectRoles(
        heads: List<ConversationHead>,
        appId: String,
        accountId: String,
        readError: String?,
    ): List<RoleChoice> {
        val saved = linkedMapOf<String, LocalArchive.LaneCard>()
        if (File(filesDir, "local-archive.sqlite").isFile) {
            LocalArchive.open(this).use { archive ->
                archive.lanes().forEach { lane -> saved[lane.appId + "\n" + lane.accountId + "\n" + lane.roleId] = lane }
            }
        }
        val rows = ArrayList<RoleChoice>()
        val seen = HashSet<String>()
        val grouped = linkedMapOf<String, MutableList<ConversationHead>>()
        heads.forEach { head ->
            val name = head.name.ifEmpty { "未命名聊天对象" }
            grouped.getOrPut(name) { mutableListOf() }.add(head)
        }
        grouped.forEach { (name, members) ->
            val ids = members.map { it.id }.toMutableList()
            var savedTotal = 0
            var sourceTotal = 0
            val problem = members.firstOrNull { it.problem.isNotEmpty() }?.problem.orEmpty()
            members.forEach { head ->
                sourceTotal += head.sourceCount
                val key = appId + "\n" + accountId + "\n" + head.id
                seen.add(key)
                savedTotal += saved[key]?.total ?: 0
            }
            saved.values.forEach { lane ->
                val key = lane.appId + "\n" + lane.accountId + "\n" + lane.roleId
                if (lane.appId != appId || lane.accountId != accountId || lane.roleName != name || key in seen) return@forEach
                seen.add(key)
                ids.add(lane.roleId)
                savedTotal += lane.total
            }
            if (sourceTotal == 0 && savedTotal == 0) return@forEach
            rows.add(RoleChoice(appId, accountId, ids, name, savedTotal, sourceTotal, problem, readError.orEmpty()))
        }
        saved.values.forEach { lane ->
            if (lane.appId == "fixture-chat") return@forEach
            val key = lane.appId + "\n" + lane.accountId + "\n" + lane.roleId
            if (key in seen || lane.appId != appId || lane.accountId != accountId) return@forEach
            seen.add(key)
            rows.add(RoleChoice(lane.appId, lane.accountId, listOf(lane.roleId), lane.roleName, lane.total, 0, "", readError.orEmpty()))
        }
        return rows.sortedWith(compareByDescending<RoleChoice> { it.sourceCount }.thenByDescending { it.saved })
    }

    private fun savedRoleChoices(): List<RoleChoice> {
        if (!File(filesDir, "local-archive.sqlite").isFile) return emptyList()
        val grouped = linkedMapOf<String, MutableList<LocalArchive.LaneCard>>()
        LocalArchive.open(this).use { archive ->
            archive.lanes().forEach { lane ->
                if (lane.appId == "fixture-chat") return@forEach
                val name = lane.roleName.ifEmpty { "未命名聊天对象" }
                val key = lane.appId + "\n" + lane.accountId + "\n" + name
                grouped.getOrPut(key) { mutableListOf() }.add(lane)
            }
        }
        return grouped.values.map { members ->
            val first = members.first()
            RoleChoice(
                first.appId,
                first.accountId,
                members.map { it.roleId },
                first.roleName.ifEmpty { "未命名聊天对象" },
                members.sumOf { it.total },
                0,
                "",
                "",
            )
        }.sortedByDescending { it.saved }
    }

    private fun selectedRoleIds(): Set<String> {
        return chosen.map { it.substringAfterLast("\n") }.filter { it.isNotEmpty() }.toSet()
    }

    private fun selectedLanes(): List<Triple<String, String, String>> {
        return chosen.map {
            val parts = it.split("\n")
            Triple(parts.getOrElse(0) { "" }, parts.getOrElse(1) { "" }, parts.getOrElse(2) { "" })
        }.filter { it.third.isNotEmpty() }
    }

    private fun selectedNames(): String {
        if (exportAll) return "全部聊天对象"
        val names = ArrayList<String>()
        if (File(filesDir, "local-archive.sqlite").isFile) {
            LocalArchive.open(this).use { archive ->
                val wanted = selectedRoleIds()
                archive.lanes().forEach { lane ->
                    if (lane.roleId in wanted && lane.roleName !in names) names.add(lane.roleName)
                }
            }
        }
        return if (names.isEmpty()) "勾选的聊天对象" else names.joinToString("、")
    }

    private fun showExportDone(uri: Uri, text: String) {
        resultFromExport = true
        place = Place.RESULT
        lastExportUri = uri
        val root = column()
        root.addView(backButton { showRoleList(RoleUse.EXPORT) })
        root.addView(heading("导出完成"))
        val status = note(text.trim())
        statusLine = status
        root.addView(status)
        root.addView(note("里面是私人聊天。你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。"))
        root.addView(actionButton("打开文件").apply {
            setOnClickListener {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW).apply {
                        setDataAndType(uri, lastExportMime)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    })
                } catch (_: Exception) {
                    status.text = "系统没有能打开这个文件的应用。文件名和保存位置已经写在上面。"
                }
            }
        })
        root.addView(actionButton("查看保存位置").apply {
            setOnClickListener { openFolder(uri, status) }
        })
        root.addView(actionButton("再次导出").apply {
            setOnClickListener { showRoleList(RoleUse.EXPORT) }
        })
        show(root)
    }

    private fun openFolder(uri: Uri, status: TextView) {
        val spot = saveSpot(uri)
        val name = displayName(uri)
        if (openDownloadList(uri, name)) {
            status.text = "已打开下载列表。\n文件名：$name\n请在这份列表里点这个文件。"
            return
        }
        if (spot.documentId != null && openDirectory(spot.documentId)) {
            status.text = "已打开保存位置。\n文件名：$name\n保存到：${spot.label}"
            return
        }
        AlertDialog.Builder(this)
            .setTitle("保存位置")
            .setMessage("文件名：$name\n保存到：${spot.label}\n\n这个文件夹不能直接打开。文件还在。")
            .setPositiveButton("打开文件") { _, _ -> openExportedFile(uri, status) }
            .setNegativeButton("知道了", null)
            .show()
    }

    private fun openDownloadList(uri: Uri, name: String): Boolean {
        val listed = Intent("android.intent.action.VIEW_DOWNLOADS").apply {
            setClassName("com.google.android.documentsui", "com.android.documentsui.ViewDownloadsActivity")
            setDataAndType(uri, lastExportMime)
            putExtra(Intent.EXTRA_TITLE, name)
            putExtra(DocumentsContract.EXTRA_INITIAL_URI, uri)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        return try {
            if (listed.resolveActivity(packageManager) == null) false
            else {
                startActivity(listed)
                true
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun openDirectory(documentId: String): Boolean {
        val folder = DocumentsContract.buildDocumentUri(
            "com.android.externalstorage.documents",
            documentId,
        )
        val view = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(folder, DocumentsContract.Document.MIME_TYPE_DIR)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val explicit = Intent(view).apply {
            setClassName("com.google.android.documentsui", "com.android.documentsui.files.FilesActivity")
        }
        for (intent in listOf(explicit, view)) {
            try {
                if (intent.resolveActivity(packageManager) == null) continue
                startActivity(intent)
                return true
            } catch (_: Exception) {
            }
        }
        return false
    }

    private fun openExportedFile(uri: Uri, status: TextView) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, lastExportMime)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            })
        } catch (_: Exception) {
            status.text = "系统没有能打开这个文件的应用。文件名和保存位置已经写在上面。"
        }
    }

    private data class SaveSpot(val documentId: String?, val label: String)

    private fun saveSpot(uri: Uri): SaveSpot {
        val docId = try {
            DocumentsContract.getDocumentId(uri)
        } catch (_: Exception) {
            null
        }
        spotFromDocumentId(docId)?.let { return it }
        spotFromCursor(uri)?.let { return it }
        val authority = uri.authority.orEmpty()
        if (uri.path.orEmpty().contains("/downloads", ignoreCase = true)) {
            return SaveSpot("primary:Download", "下载内容")
        }
        if (authority == "com.android.providers.downloads.documents" || docId?.startsWith("msf:") == true) {
            return SaveSpot("primary:Download", "下载内容")
        }
        return SaveSpot(null, "用户选定的文件夹")
    }

    private fun spotFromDocumentId(docId: String?): SaveSpot? {
        if (docId.isNullOrEmpty()) return null
        if (docId.startsWith("raw:")) return spotFromFilePath(docId.removePrefix("raw:"))
        val path = docId.substringAfter(":", "")
        if (!path.contains("/")) return null
        val parent = path.substringBeforeLast("/", "")
        if (parent.isEmpty()) return null
        return spotFromRelative(parent)
    }

    private fun spotFromCursor(uri: Uri): SaveSpot? {
        val cursor = try {
            contentResolver.query(uri, arrayOf("_data", "relative_path"), null, null, null)
        } catch (_: Exception) {
            null
        } ?: return null
        cursor.use {
            if (!it.moveToFirst()) return null
            val relative = textColumn(it, "relative_path")
            if (!relative.isNullOrBlank()) {
                spotFromRelative(relative.trim().trim('/'))?.let { spot -> return spot }
            }
            val data = textColumn(it, "_data")
            if (!data.isNullOrBlank()) spotFromFilePath(data)?.let { spot -> return spot }
        }
        return null
    }

    private fun textColumn(cursor: android.database.Cursor, name: String): String? {
        val index = cursor.getColumnIndex(name)
        if (index < 0) return null
        return cursor.getString(index)
    }

    private fun spotFromFilePath(path: String): SaveSpot? {
        val parent = path.substringBeforeLast("/", "")
        val root = "/storage/emulated/0/"
        if (!parent.startsWith(root)) return null
        return spotFromRelative(parent.removePrefix(root))
    }

    private fun spotFromRelative(relative: String): SaveSpot? {
        val folder = relative.trim().trim('/')
        if (folder.isEmpty() || folder.contains("..")) return null
        val id = if (folder.equals("Download", true)) "primary:Download" else "primary:$folder"
        val label = when {
            folder.equals("Download", true) -> "下载内容"
            folder.endsWith("/Download") -> "下载内容"
            else -> folder.substringAfterLast("/")
        }
        return SaveSpot(id, label)
    }

    private fun displayName(uri: Uri): String {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) {
                val name = cursor.getString(0)?.trim().orEmpty()
                if (name.isNotEmpty()) return name
            }
        }
        return "未命名文件"
    }

    private fun folderLabel(uri: Uri): String = saveSpot(uri).label

    private fun storedSize(uri: Uri): Long {
        return try {
            contentResolver.openFileDescriptor(uri, "r")?.use { it.statSize } ?: -1L
        } catch (_: Exception) {
            -1L
        }
    }

    private fun plainSave(text: String): String {
        return text.replace("没有新的聊天。已经保存过的不会重复。", "没有新的聊天，之前保存的都在。")
    }

    private fun actionButton(label: String, color: String = "#2F6F9F") = Button(this).apply {
        text = label
        textSize = 17f
        isAllCaps = false
        isSingleLine = false
        maxLines = 3
        minimumHeight = (52 * resources.displayMetrics.density).toInt()
        setTextColor(Color.WHITE)
        background = GradientDrawable().apply {
            cornerRadius = 36f
            setColor(Color.parseColor(color))
        }
    }

    private fun supportedLabel(): String {
        val names = SourceRegistry.supported.joinToString("、") { it.displayName }
        return if (names.isEmpty()) "暂不支持" else "可以选择：$names。其他软件暂不支持。"
    }
}

private data class RoleChoice(
    val appId: String,
    val accountId: String,
    val roleIds: List<String>,
    val name: String,
    val saved: Int,
    val sourceCount: Int,
    val problem: String,
    val readError: String,
) {
    fun keys(): List<String> = roleIds.filter { it.isNotEmpty() }.map { appId + "\n" + accountId + "\n" + it }
}
