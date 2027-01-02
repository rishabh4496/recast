package app.recast.phone

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.io.File
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class ConnectionConfig(
    val origin: Origin,
    val fingerprintHex: String,
    val token: String,
    val deviceId: String,
    val deviceName: String
)

/**
 * Stores the pairing token encrypted with an Android Keystore AES-256-GCM key inside private
 * SharedPreferences. Backups and device transfers are disabled in AndroidManifest.
 */
class SecureStore(context: Context) {
    private val appContext = context.applicationContext
    private val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun isConnected(): Boolean = loadConnection() != null

    fun loadConnection(): ConnectionConfig? {
        val host = prefs.getString(KEY_HOST, null)?.takeIf { it.isNotBlank() } ?: return null
        val port = prefs.getInt(KEY_PORT, -1)
        if (port !in 1..65535) return null
        val fp = Pinning.normalizeHexFingerprint(prefs.getString(KEY_FINGERPRINT, null)) ?: return null
        val token = decryptToken(prefs.getString(KEY_TOKEN_ENC, null)) ?: return null
        if (token.isBlank()) return null
        val deviceId = prefs.getString(KEY_DEVICE_ID, "").orEmpty()
        val deviceName = prefs.getString(KEY_DEVICE_NAME, "").orEmpty()
        return ConnectionConfig(Origin(host, port), fp, token, deviceId, deviceName)
    }

    fun saveConnection(config: ConnectionConfig) {
        val normalizedFp = Pinning.normalizeHexFingerprint(config.fingerprintHex)
            ?: throw IllegalArgumentException("Invalid certificate fingerprint")
        val encrypted = encryptToken(config.token)
        prefs.edit()
            .putString(KEY_HOST, config.origin.host)
            .putInt(KEY_PORT, config.origin.port)
            .putString(KEY_FINGERPRINT, normalizedFp)
            .putString(KEY_TOKEN_ENC, encrypted)
            .putString(KEY_DEVICE_ID, config.deviceId)
            .putString(KEY_DEVICE_NAME, config.deviceName)
            .apply()
    }

    /** Updates only the computer address while keeping the pinned certificate and token. */
    fun updateOrigin(newOrigin: Origin): ConnectionConfig? {
        val current = loadConnection() ?: return null
        val updated = current.copy(origin = newOrigin)
        prefs.edit()
            .putString(KEY_HOST, newOrigin.host)
            .putInt(KEY_PORT, newOrigin.port)
            .apply()
        return updated
    }

    fun clearConnection() {
        prefs.edit()
            .remove(KEY_HOST)
            .remove(KEY_PORT)
            .remove(KEY_FINGERPRINT)
            .remove(KEY_TOKEN_ENC)
            .remove(KEY_DEVICE_ID)
            .remove(KEY_DEVICE_NAME)
            .apply()
    }

    /** GitHub fine-grained token for read-only release checks, encrypted with the Android Keystore key. */
    fun loadGitHubToken(): String? = decryptToken(prefs.getString(KEY_GITHUB_TOKEN_ENC, null))
        ?.takeIf { it.isNotBlank() }

    fun saveGitHubToken(token: String) {
        val clean = token.trim()
        require(clean.isNotEmpty()) { "Enter a GitHub token" }
        prefs.edit().putString(KEY_GITHUB_TOKEN_ENC, encryptToken(clean)).apply()
    }

    fun clearGitHubToken() {
        prefs.edit().remove(KEY_GITHUB_TOKEN_ENC).apply()
    }

    fun hasDismissedUpdateSetup(): Boolean = prefs.getBoolean(KEY_UPDATE_SETUP_DISMISSED, false)

    fun dismissUpdateSetup() {
        prefs.edit().putBoolean(KEY_UPDATE_SETUP_DISMISSED, true).apply()
    }

    fun savePendingUpdateApk(path: String?) {
        prefs.edit().apply {
            if (path.isNullOrBlank()) remove(KEY_PENDING_UPDATE_APK) else putString(KEY_PENDING_UPDATE_APK, path)
        }.apply()
    }

    fun loadPendingUpdateApk(): File? = prefs.getString(KEY_PENDING_UPDATE_APK, null)
        ?.takeIf { it.isNotBlank() }?.let(::File)

    /**
     * Remembers the camera captures that were requested, so a capture taken while the app was
     * killed can still be found when the camera returns. Keeping them in memory lost the photo.
     */
    fun savePendingCapture(photoPath: String?, videoPath: String?) {
        prefs.edit().apply {
            if (photoPath.isNullOrBlank()) remove(KEY_PENDING_CAPTURE_PHOTO) else putString(KEY_PENDING_CAPTURE_PHOTO, photoPath)
            if (videoPath.isNullOrBlank()) remove(KEY_PENDING_CAPTURE_VIDEO) else putString(KEY_PENDING_CAPTURE_VIDEO, videoPath)
        }.apply()
    }

    fun loadPendingCapturePaths(): List<String> = listOfNotNull(
        prefs.getString(KEY_PENDING_CAPTURE_PHOTO, null)?.takeIf { it.isNotBlank() },
        prefs.getString(KEY_PENDING_CAPTURE_VIDEO, null)?.takeIf { it.isNotBlank() }
    )

    fun clearPendingCapture() {
        prefs.edit().remove(KEY_PENDING_CAPTURE_PHOTO).remove(KEY_PENDING_CAPTURE_VIDEO).apply()
    }

    fun pendingShareDir(): File = File(appContext.filesDir, "pending_share").apply { mkdirs() }

    fun getPendingSharedFiles(): List<File> {
        return PendingShareFiles.readyFiles(File(appContext.filesDir, "pending_share"))
    }

    fun clearPendingSharedFiles() {
        val dir = File(appContext.filesDir, "pending_share")
        if (dir.exists()) {
            dir.listFiles()?.forEach { it.delete() }
        }
    }

    private fun getOrCreateKey(): SecretKey {
        val keyStore = KeyStore.getInstance(KEYSTORE_PROVIDER).apply { load(null) }
        val existing = keyStore.getKey(KEY_ALIAS, null)
        if (existing is SecretKey) return existing

        val spec = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()

        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE_PROVIDER).run {
            init(spec)
            generateKey()
        }
    }

    private fun encryptToken(token: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val iv = cipher.iv
        val ciphertext = cipher.doFinal(token.toByteArray(StandardCharsets.UTF_8))
        val combined = ByteArray(1 + iv.size + ciphertext.size)
        combined[0] = iv.size.toByte()
        System.arraycopy(iv, 0, combined, 1, iv.size)
        System.arraycopy(ciphertext, 0, combined, 1 + iv.size, ciphertext.size)
        return Base64.encodeToString(combined, Base64.NO_WRAP)
    }

    private fun decryptToken(encoded: String?): String? {
        if (encoded.isNullOrBlank()) return null
        return try {
            val combined = Base64.decode(encoded, Base64.NO_WRAP)
            if (combined.size < 2) return null
            val ivSize = combined[0].toInt() and 0xFF
            if (combined.size <= 1 + ivSize) return null
            val iv = combined.copyOfRange(1, 1 + ivSize)
            val ciphertext = combined.copyOfRange(1 + ivSize, combined.size)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(128, iv))
            String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8)
        } catch (_: Exception) {
            null
        }
    }

    companion object {
        private const val PREFS_NAME = "recast_secure"
        private const val KEYSTORE_PROVIDER = "AndroidKeyStore"
        private const val KEY_ALIAS = "recast_token_key"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"

        private const val KEY_HOST = "origin_host"
        private const val KEY_PORT = "origin_port"
        private const val KEY_FINGERPRINT = "cert_fp"
        private const val KEY_TOKEN_ENC = "token_enc"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_DEVICE_NAME = "device_name"
        private const val KEY_GITHUB_TOKEN_ENC = "github_read_token_enc"
        private const val KEY_UPDATE_SETUP_DISMISSED = "update_setup_dismissed"
        private const val KEY_PENDING_UPDATE_APK = "pending_update_apk"
        private const val KEY_PENDING_CAPTURE_PHOTO = "pending_capture_photo"
        private const val KEY_PENDING_CAPTURE_VIDEO = "pending_capture_video"
    }
}
