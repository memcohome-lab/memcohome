package org.memorysymbiosis.app

import android.database.sqlite.SQLiteDatabase
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.util.Log
import android.view.View
import android.widget.Button
import android.widget.TextView
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** 测试构建替换正式包里的空入口。正式源码目录不会编译这个文件。 */
object FictionalSession {
    fun onCreate(activity: MainActivity) {
        if (!ReleaseFlags.fictionalTools) return
        if (activity.intent?.getBooleanExtra("oss_r17_later", false) == true) {
            File(activity.filesDir, "r17-later.flag").writeText("1")
        }
        if (activity.intent?.getBooleanExtra("oss_r17_check", false) == true) {
            Thread {
                val report = try {
                    runR17Check(activity)
                } catch (error: Exception) {
                    "R17_FAIL " + error.javaClass.simpleName
                }
                val dir = activity.getExternalFilesDir(null) ?: activity.filesDir
                File(dir, "r17-report.txt").writeText(report)
                Log.i("MsOssR17", report)
            }.start()
        }
        val status = activity.statusLine ?: TextView(activity)
        if (activity.intent?.getBooleanExtra("oss_fictional", false) == true) {
            runFictional(activity, status, emptyList(), activity.intent?.getBooleanExtra("oss_fictional_later", false) == true)
        }
        if (activity.intent?.getBooleanExtra("oss_local_view", false) == true) {
            val summary = LocalArchive.viewSummary(activity)
            activity.statusLine?.text = summary
            Log.i("MsOssLocal", summary)
        }
        if (activity.intent?.getBooleanExtra("oss_local_backup", false) == true) {
            val summary = try {
                LocalArchive.backupRoundTrip(activity)
            } catch (_: Exception) {
                "备份核对没有通过。手机上的回忆没有改动。"
            }
            activity.statusLine?.text = summary
            Log.i("MsOssLocal", summary)
        }
        if (activity.intent?.getBooleanExtra("oss_restore_drill", false) == true) {
            runRestoreDrill(activity, status, emptyList())
        }
        if (activity.intent?.getBooleanExtra("oss_show_server", false) == true) {
            activity.openServerPage()
        }
        if (activity.intent?.getBooleanExtra("oss_show_sync_roles", false) == true) {
            activity.openSyncRolesForCheck()
        }
        if (activity.intent?.getBooleanExtra("oss_server_drill", false) == true) {
            Thread {
                val report = try {
                    runServerDrill(activity)
                } catch (error: Exception) {
                    "SERVER_FAIL " + error.javaClass.simpleName
                }
                val dir = activity.getExternalFilesDir(null) ?: activity.filesDir
                File(dir, "server-drill.txt").writeText(report)
                Log.i("MsOssServer", report)
            }.start()
        }
    }

    fun uploadPrepared(
        activity: MainActivity,
        server: String,
        token: String,
        only: Set<String>,
        onProgress: ((Int) -> Unit)?,
    ): String = uploadSnapshot(activity, server, token, only, onProgress, laterWanted(activity))

    fun homeNote(activity: MainActivity): TextView? = null

    fun moreButton(activity: MainActivity, status: TextView, controls: MutableList<View>): View? = null

    fun preparedSave(): Boolean = ReleaseFlags.fictionalTools

    fun preparedAppId(): String = FictionalSource.appId

    fun preparedAccount(): String = FictionalSource.account

    fun listPrepared(activity: MainActivity): List<ConversationHead> {
        val file = File(activity.cacheDir, "fictional-four.sqlite")
        FictionalSource.writeFour(file, laterWanted(activity))
        val database = SQLiteDatabase.openDatabase(file.path, null, SQLiteDatabase.OPEN_READONLY)
        return try {
            FictionalSource.readConversations(database)
        } finally {
            database.close()
        }
    }

    fun savePrepared(activity: MainActivity, only: Set<String>): String {
        val file = File(activity.cacheDir, "fictional-four.sqlite")
        return try {
            FictionalSource.writeFour(file, laterWanted(activity))
            val text = PhoneSync(activity).savePreparedOnPhone(FictionalSource, file, FictionalSource.account, only)
            if (laterWanted(activity)) File(activity.filesDir, "r17-later.flag").delete()
            text
        } finally {
            file.delete()
            listOf("-wal", "-shm", "-journal").forEach { File(file.path + it).delete() }
        }
    }

    private fun uploadSnapshot(
        activity: MainActivity,
        server: String,
        token: String,
        only: Set<String>,
        onProgress: ((Int) -> Unit)?,
        later: Boolean,
    ): String {
        val file = File(activity.cacheDir, "fictional-four.sqlite")
        return try {
            FictionalSource.writeFour(file, later)
            PhoneSync(activity).syncPrepared(server, token, FictionalSource, file, FictionalSource.account, only, onProgress)
        } finally {
            file.delete()
            listOf("-wal", "-shm", "-journal").forEach { File(file.path + it).delete() }
        }
    }

    private fun runServerDrill(activity: MainActivity): String {
        val lines = ArrayList<String>()
        val server = "http://127.0.0.1:8793"
        val token = drillToken()
        val heads = listPrepared(activity)
        lines.add("角色 " + heads.size + " 个：" + heads.joinToString("、") { it.name })
        if (heads.size != 4) return lines.joinToString("\n") + "\nSERVER_FAIL roles"
        var peak = 0
        val failed = uploadSnapshot(activity, "http://127.0.0.1:9", token, heads.map { it.id }.toSet(), null, false)
        lines.add("失败：" + failed)
        if ("今天新增" in failed || "已成功保存" in failed || "没有新的聊天" in failed) {
            return lines.joinToString("\n") + "\nSERVER_FAIL false-success"
        }
        val first = uploadSnapshot(activity, server, token, heads.map { it.id }.toSet(), { peak = maxOf(peak, it) }, false)
        lines.add("第一次：" + first)
        lines.add("进度到过 $peak")
        if ("今天新增" !in first || peak <= 0) return lines.joinToString("\n") + "\nSERVER_FAIL first"
        val second = uploadSnapshot(activity, server, token, heads.map { it.id }.toSet(), null, true)
        lines.add("第二次：" + second)
        if ("今天新增" !in second && "改过" !in second) return lines.joinToString("\n") + "\nSERVER_FAIL second"
        val third = uploadSnapshot(activity, server, token, heads.map { it.id }.toSet(), null, true)
        lines.add("第三次：" + third)
        if ("没有新的聊天" !in third) return lines.joinToString("\n") + "\nSERVER_FAIL repeat"
        val home = webText(server, token, "/")
        val jia = webText(server, token, "/lane?app=fixture-chat&account=10001&role=si_jia")
        val bing = webText(server, token, "/lane?app=fixture-chat&account=10001&role=si_bing")
        val edited = "这句改过" in jia || "这句改过" in webText(server, token, "/lane?app=fixture-chat&account=10001&name=" + URLEncoder.encode("角色乙", "UTF-8"))
        lines.add("网页首页四个名字=" + listOf("角色甲", "角色乙", "角色丙", "角色丁").all { it in home })
        lines.add("甲页有原话=" + ("同一句虚构原话" in jia) + " 甲页没有丙=" + ("角色丙的第一句" !in jia))
        lines.add("丙页有丙=" + ("角色丙的第一句" in bing) + " 丙页没有甲=" + ("同一句虚构原话" !in bing))
        lines.add("改过的句子在网页=" + edited)
        lines.add("后来的句子在网页=" + ("角色甲后来又说了一句" in jia))
        if ("角色丙的第一句" in jia || "同一句虚构原话" in bing || "角色甲后来又说了一句" !in jia || !edited) {
            return lines.joinToString("\n") + "\nSERVER_FAIL web"
        }
        return lines.joinToString("\n") + "\nSERVER_OK"
    }

    private fun drillToken(): String {
        val digest = MessageDigest.getInstance("SHA-256").digest("memory-symbiosis-fictional-drill".toByteArray())
        val out = StringBuilder()
        for (index in 0 until 8) {
            val value = digest[index].toInt() and 0xff
            out.append("0123456789abcdef"[value ushr 4])
            out.append("0123456789abcdef"[value and 0x0f])
        }
        return out.toString()
    }

    private fun webText(server: String, token: String, path: String): String {
        val login = URL("$server/login").openConnection() as HttpURLConnection
        login.instanceFollowRedirects = false
        login.requestMethod = "POST"
        login.doOutput = true
        login.connectTimeout = 20000
        login.readTimeout = 20000
        val body = "password=" + URLEncoder.encode(token, "UTF-8")
        login.outputStream.use { it.write(body.toByteArray()) }
        login.responseCode
        val cookie = (login.getHeaderField("Set-Cookie") ?: "").substringBefore(";")
        login.disconnect()
        val page = URL(server + path).openConnection() as HttpURLConnection
        page.instanceFollowRedirects = false
        page.connectTimeout = 20000
        page.readTimeout = 20000
        if (cookie.isNotEmpty()) page.setRequestProperty("Cookie", cookie)
        val text = page.inputStream.bufferedReader().readText()
        page.disconnect()
        return text
    }

    private fun laterWanted(activity: MainActivity): Boolean {
        return File(activity.filesDir, "r17-later.flag").isFile ||
            activity.intent?.getBooleanExtra("oss_fictional_later", false) == true
    }

    private fun runFictional(
        activity: MainActivity,
        status: TextView,
        controls: List<View>,
        includeLater: Boolean,
    ) {
        if (!activity.running.compareAndSet(false, true)) {
            status.text = "正在保存，请稍等。"
            return
        }
        controls.forEach { it.isEnabled = false }
        status.text = "正在保存虚构测试。这一步不读取 EVE，也不上传。"
        Thread {
            val file = File(activity.cacheDir, "fictional-phone.sqlite")
            val text = try {
                FictionalSource.write(file, includeLater)
                PhoneSync(activity).savePreparedOnPhone(FictionalSource, file, FictionalSource.account)
            } catch (_: Exception) {
                Protocol.userResult("failed", 0, 0, false)
            } finally {
                file.delete()
            }
            Log.i("MsOssFictional", text)
            activity.runOnUiThread {
                status.text = text
                activity.running.set(false)
                controls.forEach { it.isEnabled = true }
            }
        }.start()
    }

    private fun runRestoreDrill(activity: MainActivity, status: TextView, controls: List<View>) {
        if (!activity.running.compareAndSet(false, true)) {
            status.text = "正在保存，请稍等。"
            return
        }
        controls.forEach { it.isEnabled = false }
        status.text = "正在用虚构备份做安全演练。不读取 EVE。"
        Thread {
            val report = try {
                drillRestore(activity)
            } catch (error: Exception) {
                Log.i("MsOssLocal", "drill-fail " + error.javaClass.simpleName)
                "演练没有完成。手机上原来的回忆还在。"
            }
            Log.i("MsOssLocal", report)
            activity.runOnUiThread {
                status.text = report
                activity.running.set(false)
                controls.forEach { it.isEnabled = true }
            }
        }.start()
    }

    private fun drillRestore(activity: MainActivity): String {
        val archive = File(activity.filesDir, "local-archive.sqlite")
        val progress = File(activity.filesDir, "sync-progress.json")
        if (!archive.isFile) return "演练没有完成。手机上还没有虚构档案。"
        val before = LocalArchive.storedCount(activity)
        val identity = LocalArchive.readOnlyIdentity(archive)
        val archiveHash = sha256(archive)
        val progressHash = sha256(progress)
        val keep = File(activity.cacheDir, "drill-keep.zip")
        val empty = File(activity.cacheDir, "drill-empty.sqlite")
        val bad = File(activity.cacheDir, "drill-bad.zip")
        try {
            keep.outputStream().use { LocalArchive.exportTo(activity, it) }
            empty.delete()
            SQLiteDatabase.openOrCreateDatabase(empty, null).close()
            ZipOutputStream(bad.outputStream()).use { zip ->
                zip.putNextEntry(ZipEntry("manifest.json"))
                zip.write("""{"kind":"memory-symbiosis-backup","schema":3,"product_version":"0.2.1"}""".toByteArray())
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("archive.sqlite"))
                empty.inputStream().use { it.copyTo(zip) }
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("sync-progress.json"))
                if (progress.isFile) progress.inputStream().use { it.copyTo(zip) }
                else zip.write("""{"version":2,"legacy":{"lanes":{},"anomalies":{}},"servers":{}}""".toByteArray())
                zip.closeEntry()
            }
            var rejected = false
            try {
                bad.inputStream().use { LocalArchive.restoreFrom(activity, it) }
            } catch (_: Exception) {
                rejected = true
            }
            val unchanged = rejected &&
                LocalArchive.storedCount(activity) == before &&
                LocalArchive.readOnlyIdentity(archive) == identity &&
                sha256(archive) == archiveHash &&
                sha256(progress) == progressHash
            if (!unchanged) {
                keep.inputStream().use { LocalArchive.restoreFrom(activity, it) }
                Log.i("MsOssLocal", "DRILL_FAIL empty")
                return "演练没有完成。空备份没有被安全拒绝，已放回演练前的备份。"
            }
            val first = saveNinth(activity)
            if ("今天新增 1 条" !in first) {
                keep.inputStream().use { LocalArchive.restoreFrom(activity, it) }
                Log.i("MsOssLocal", "DRILL_FAIL increment")
                return "演练没有完成。恢复前的增量没有加上，已放回演练前的备份。"
            }
            keep.inputStream().use { LocalArchive.restoreFrom(activity, it) }
            if (LocalArchive.storedCount(activity) != before || LocalArchive.readOnlyIdentity(archive) != identity) {
                Log.i("MsOssLocal", "DRILL_FAIL restore")
                return "演练没有完成。恢复后的条数或档案身份不对。"
            }
            val second = saveNinth(activity)
            val third = saveNinth(activity)
            val after = LocalArchive.storedCount(activity)
            if ("今天新增 1 条" !in second || "没有新的聊天" !in third || after != before + 1) {
                keep.inputStream().use { LocalArchive.restoreFrom(activity, it) }
                Log.i("MsOssLocal", "DRILL_FAIL resume")
                return "演练没有完成。恢复后的增量没有接上，已放回演练前的备份。"
            }
            if (LocalArchive.readOnlyIdentity(archive) != identity) {
                Log.i("MsOssLocal", "DRILL_FAIL identity")
                return "演练没有完成。增量之后档案身份变了。"
            }
            Log.i("MsOssLocal", "DRILL_OK before=$before after=$after")
            return "演练完成。空备份已拒绝，条数仍是 $before。恢复后新增 1 条，再保存一次没有新的。现在是 $after 条。"
        } finally {
            keep.delete()
            empty.delete()
            bad.delete()
            listOf("-wal", "-shm", "-journal").forEach { File(empty.path + it).delete() }
        }
    }

    private fun saveNinth(activity: MainActivity): String {
        val snap = File(activity.cacheDir, "fictional-phone.sqlite")
        return try {
            FictionalSource.write(snap, includeLater = true, includeNinth = true)
            PhoneSync(activity).savePreparedOnPhone(FictionalSource, snap, FictionalSource.account)
        } finally {
            snap.delete()
            listOf("-wal", "-shm", "-journal").forEach { File(snap.path + it).delete() }
        }
    }

    private fun runR17Check(activity: MainActivity): String {
        listOf("local-archive.sqlite", "sync-progress.json", "sync-progress.json.bak", "r17-later.flag").forEach {
            File(activity.filesDir, it).delete()
        }
        val lines = ArrayList<String>()
        val snap = File(activity.cacheDir, "r17-enum.sqlite")
        FictionalSource.writeFour(snap, false)
        val database = SQLiteDatabase.openDatabase(snap.path, null, SQLiteDatabase.OPEN_READONLY)
        val heads = try {
            FictionalSource.readConversations(database)
        } finally {
            database.close()
        }
        val listed = SQLiteDatabase.openDatabase(snap.path, null, SQLiteDatabase.OPEN_READONLY).use {
            FictionalSource.listedOnly(it)
        }
        snap.delete()
        lines.add("名单里只有 $listed 个，实际读出 ${heads.size} 个：" + heads.joinToString("、") { it.name })
        if (listed != 2 || heads.size != 4) return lines.joinToString("\n") + "\nR17_FAIL enum"
        val first = savePrepared(activity, heads.map { it.id }.toSet())
        lines.add("第一次：" + first)
        if ("今天新增" !in first) return lines.joinToString("\n") + "\nR17_FAIL first"
        val lanes = LocalArchive.open(activity).use { it.lanes() }
        lines.add("档案里有 ${lanes.size} 个聊天对象：" + lanes.joinToString("、") { it.roleName + it.total + "条" })
        if (lanes.size != 4) return lines.joinToString("\n") + "\nR17_FAIL lanes"
        val second = savePrepared(activity, heads.map { it.id }.toSet())
        lines.add("第二次：" + second)
        if ("没有新的聊天" !in second) return lines.joinToString("\n") + "\nR17_FAIL repeat"
        val progress = File(activity.filesDir, "sync-progress.json")
        val before = sha256(progress)
        val dir = activity.getExternalFilesDir(null) ?: activity.filesDir
        val one = File(dir, "r17-one.txt")
        val all = File(dir, "r17-all.md")
        LocalArchive.open(activity).use { archive ->
            one.outputStream().use {
                archive.exportChat(it, "txt", FictionalSource.appId, FictionalSource.account, "si_bing", false)
            }
            all.outputStream().use {
                archive.exportChat(it, "md", FictionalSource.appId, FictionalSource.account, "", true)
            }
        }
        val after = sha256(progress)
        val oneText = one.readText()
        val allText = all.readText()
        lines.add("只导出丙：" + one.length() + " 字节，含丙=" + oneText.contains("角色丙") + "，含甲=" + oneText.contains("角色甲"))
        lines.add("全部导出含四个名字=" + listOf("角色甲", "角色乙", "角色丙", "角色丁").all { it in allText })
        lines.add("导出前后进度一致=" + (before == after && before.isNotEmpty()))
        if (!oneText.contains("角色丙") || oneText.contains("角色甲") || before != after) {
            return lines.joinToString("\n") + "\nR17_FAIL export"
        }
        val bingBefore = LocalArchive.open(activity).use { archive ->
            archive.lanes().firstOrNull { it.roleId == "si_bing" }?.total ?: 0
        }
        File(activity.filesDir, "r17-later.flag").writeText("1")
        val third = savePrepared(activity, setOf("si_jia", "si_yi"))
        lines.add("增量：" + third)
        val lanesAfter = LocalArchive.open(activity).use { it.lanes() }
        val yi = lanesAfter.firstOrNull { it.roleId == "si_yi" }?.total ?: 0
        val jia = lanesAfter.firstOrNull { it.roleId == "si_jia" }?.total ?: 0
        val bing = lanesAfter.firstOrNull { it.roleId == "si_bing" }?.total ?: 0
        lines.add("甲 $jia 条，乙 $yi 条，丙 $bing 条")
        if ("今天新增" !in third && "改过" !in third) return lines.joinToString("\n") + "\nR17_FAIL later"
        if (jia < 4 || yi < 1 || bing != bingBefore || bing < 1) return lines.joinToString("\n") + "\nR17_FAIL counts"
        return lines.joinToString("\n") + "\nR17_OK"
    }

    private fun sha256(file: File): String {
        if (!file.isFile) return ""
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(65536)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        val bytes = digest.digest()
        val out = StringBuilder(bytes.size * 2)
        for (byte in bytes) {
            val value = byte.toInt() and 0xff
            out.append("0123456789abcdef"[value ushr 4])
            out.append("0123456789abcdef"[value and 0x0f])
        }
        return out.toString()
    }
}
