package org.memorysymbiosis.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** 连接口令放在 Android Keystore 里，不写进普通配置。 */
internal object SecretStore {
    private const val ALIAS = "memory-symbiosis-config"
    private const val FILE_NAME = "server-secret.bin"

    data class Saved(val url: String, val token: String)

    fun save(context: Context, url: String, token: String): Boolean {
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key())
            val encrypted = cipher.doFinal(JSONObject().put("url", url).put("token", token).toString().toByteArray())
            val target = File(context.filesDir, FILE_NAME)
            val temporary = File(target.path + ".tmp")
            FileOutputStream(temporary).use { out ->
                out.write(cipher.iv.size)
                out.write(cipher.iv)
                out.write(encrypted)
                out.fd.sync()
            }
            move(temporary, target)
            true
        } catch (_: Exception) {
            false
        }
    }

    /** 读失败时返回 null。调用方不能把它当成一份空配置悄悄继续。 */
    fun load(context: Context): Saved? {
        val file = File(context.filesDir, FILE_NAME)
        if (!file.isFile) return Saved("", "")
        return try {
            val raw = file.readBytes()
            if (raw.isEmpty()) return null
            val ivLength = raw[0].toInt() and 0xff
            if (ivLength < 12 || raw.size <= 1 + ivLength) return null
            val iv = raw.copyOfRange(1, 1 + ivLength)
            val body = raw.copyOfRange(1 + ivLength, raw.size)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, iv))
            val plain = JSONObject(String(cipher.doFinal(body)))
            Saved(plain.optString("url"), plain.optString("token"))
        } catch (_: Exception) {
            null
        }
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore")
        store.load(null)
        val existing = store.getKey(ALIAS, null) as? SecretKey
        if (existing != null) return existing
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build()
        generator.init(spec)
        return generator.generateKey()
    }

    private fun move(from: File, to: File) {
        try {
            Files.move(from.toPath(), to.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
        } catch (_: AtomicMoveNotSupportedException) {
            Files.move(from.toPath(), to.toPath(), StandardCopyOption.REPLACE_EXISTING)
        }
    }
}
