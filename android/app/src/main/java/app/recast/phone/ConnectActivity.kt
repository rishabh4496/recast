package app.recast.phone

import android.content.Intent
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.util.Locale
import java.util.concurrent.Executors
import javax.net.ssl.SSLException

class ConnectActivity : AppCompatActivity() {
    private enum class ScreenMode { SCAN, MANUAL, FINGERPRINT, BUSY }

    private lateinit var store: SecureStore
    private val io = Executors.newSingleThreadExecutor()

    private lateinit var titleView: TextView
    private lateinit var subtitleView: TextView
    private lateinit var pendingBanner: TextView
    private lateinit var errorBanner: TextView
    private lateinit var scanSection: LinearLayout
    private lateinit var manualSection: LinearLayout
    private lateinit var codeGroup: LinearLayout
    private lateinit var manualSubmitButton: Button
    private lateinit var manualBackButton: Button
    private lateinit var fingerprintSection: LinearLayout
    private lateinit var fingerprintShort: TextView
    private lateinit var fingerprintFull: TextView
    private lateinit var busySection: LinearLayout
    private lateinit var busyText: TextView
    private lateinit var addressInput: EditText
    private lateinit var codeInput: EditText

    private var updateAddressMode = false
    private var pendingManualOrigin: Origin? = null
    private var pendingManualCode: String? = null
    private var pendingManualFp: String? = null
    private var screenMode = ScreenMode.SCAN

    private val scanLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        when (result.resultCode) {
            RESULT_OK -> {
                val raw = result.data?.getStringExtra(ScanActivity.EXTRA_QR_TEXT)
                val info = Pinning.parsePairingLink(raw)
                if (info == null) {
                    showError(getString(R.string.err_invalid_qr))
                } else {
                    pairWithComputer(info.origin, info.code, info.fingerprintHex, PairingEntryPoint.QR_SCAN)
                }
            }
            ScanActivity.RESULT_MANUAL -> showManualMode()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_connect)
        applyBarAppearance()

        store = SecureStore(this)
        updateAddressMode = savedInstanceState?.getBoolean(STATE_UPDATE_ADDRESS)
            ?: intent.getBooleanExtra(EXTRA_UPDATE_ADDRESS, false)

        val root = findViewById<ScrollView>(R.id.connectRoot)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or
                    WindowInsetsCompat.Type.displayCutout() or
                    WindowInsetsCompat.Type.ime()
            )
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }

        titleView = findViewById(R.id.connectTitle)
        subtitleView = findViewById(R.id.connectSubtitle)
        pendingBanner = findViewById(R.id.pendingBanner)
        errorBanner = findViewById(R.id.errorBanner)
        scanSection = findViewById(R.id.scanSection)
        manualSection = findViewById(R.id.manualSection)
        codeGroup = findViewById(R.id.codeGroup)
        manualSubmitButton = findViewById(R.id.manualSubmitButton)
        manualBackButton = findViewById(R.id.manualBackButton)
        fingerprintSection = findViewById(R.id.fingerprintSection)
        fingerprintShort = findViewById(R.id.fingerprintShort)
        fingerprintFull = findViewById(R.id.fingerprintFull)
        busySection = findViewById(R.id.busySection)
        busyText = findViewById(R.id.busyText)
        addressInput = findViewById(R.id.addressInput)
        codeInput = findViewById(R.id.codeInput)

        findViewById<Button>(R.id.scanButton).setOnClickListener {
            hideError()
            scanLauncher.launch(Intent(this, ScanActivity::class.java))
        }
        findViewById<Button>(R.id.manualToggleButton).setOnClickListener {
            hideError()
            showManualMode()
        }
        manualSubmitButton.setOnClickListener {
            hideError()
            if (updateAddressMode) handleUpdateAddress() else handleManualCheck()
        }
        manualBackButton.setOnClickListener {
            hideError()
            if (updateAddressMode) {
                finish()
            } else {
                showScanMode()
            }
        }
        findViewById<Button>(R.id.trustButton).setOnClickListener {
            val origin = pendingManualOrigin ?: return@setOnClickListener
            val code = pendingManualCode ?: return@setOnClickListener
            val fp = pendingManualFp ?: return@setOnClickListener
            pairWithComputer(origin, code, fp, PairingEntryPoint.MANUAL)
        }
        findViewById<Button>(R.id.rejectButton).setOnClickListener {
            returnToManualEntry()
        }
        // Back on the fingerprint check returns to the typed address and code, as Reject does. On the other
        // screens Back keeps its normal meaning. Before, Back closed the app and lost what was typed.
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (screenMode == ScreenMode.FINGERPRINT) {
                    returnToManualEntry()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                    isEnabled = true    // Android 12+ keeps a root screen alive, so this is needed again
                }
            }
        })

        if (updateAddressMode) {
            val current = store.loadConnection()
            if (current == null) {
                updateAddressMode = false
            } else {
                titleView.setText(R.string.connect_update_title)
                subtitleView.setText(R.string.connect_update_subtitle)
                addressInput.setText(current.origin.displayHost)
                codeGroup.visibility = View.GONE
                manualSubmitButton.setText(R.string.connect_save_address)
                manualBackButton.setText(R.string.connect_cancel)
                showManualMode()
            }
        }

        if (savedInstanceState == null) {
            intent.getStringExtra(EXTRA_MESSAGE)?.takeIf { it.isNotBlank() }?.let { showError(it) }
        } else {
            restoreScreenState(savedInstanceState)
        }
        refreshPendingBanner()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(STATE_UPDATE_ADDRESS, updateAddressMode)
        outState.putString(STATE_SCREEN_MODE, screenMode.name)
        outState.putString(STATE_ADDRESS, addressInput.text?.toString())
        outState.putString(STATE_CODE, codeInput.text?.toString())
        outState.putString(STATE_PENDING_HOST, pendingManualOrigin?.host)
        outState.putInt(STATE_PENDING_PORT, pendingManualOrigin?.port ?: -1)
        outState.putString(STATE_PENDING_CODE, pendingManualCode)
        outState.putString(STATE_PENDING_FINGERPRINT, pendingManualFp)
        outState.putString(STATE_ERROR_TEXT, errorBanner.text?.toString())
        outState.putBoolean(STATE_ERROR_VISIBLE, errorBanner.visibility == View.VISIBLE)
    }

    private fun restoreScreenState(state: Bundle) {
        addressInput.setText(state.getString(STATE_ADDRESS).orEmpty())
        codeInput.setText(state.getString(STATE_CODE).orEmpty())
        val host = state.getString(STATE_PENDING_HOST)
        val port = state.getInt(STATE_PENDING_PORT, -1)
        pendingManualOrigin = if (host != null && port in 1..65535) Origin(host, port) else null
        pendingManualCode = state.getString(STATE_PENDING_CODE)
        pendingManualFp = state.getString(STATE_PENDING_FINGERPRINT)
        pendingManualFp?.let { fingerprint ->
            fingerprintShort.text = Pinning.formatFingerprintShort(fingerprint)
            fingerprintFull.text = Pinning.formatFingerprintFull(fingerprint)
        }
        when (runCatching { ScreenMode.valueOf(state.getString(STATE_SCREEN_MODE).orEmpty()) }.getOrNull()) {
            ScreenMode.SCAN -> showScanMode()
            ScreenMode.MANUAL, ScreenMode.BUSY -> showManualMode()
            ScreenMode.FINGERPRINT -> if (pendingManualOrigin != null && pendingManualCode != null && pendingManualFp != null) {
                showFingerprintMode()
            } else {
                showManualMode()
            }
            null -> showManualMode()
        }
        if (state.getBoolean(STATE_ERROR_VISIBLE)) {
            showError(state.getString(STATE_ERROR_TEXT).orEmpty())
        } else {
            hideError()
        }
    }

    override fun onResume() {
        super.onResume()
        if (!updateAddressMode && store.isConnected()) {
            openMainAndFlushPending()
            return
        }
        refreshPendingBanner()
    }

    override fun onDestroy() {
        io.shutdownNow()
        super.onDestroy()
    }

    private fun refreshPendingBanner() {
        val pendingCount = store.getPendingSharedFiles().size
        if (pendingCount <= 0) {
            pendingBanner.visibility = View.GONE
        } else {
            pendingBanner.visibility = View.VISIBLE
            pendingBanner.text = if (pendingCount == 1) {
                getString(R.string.connect_pending_one)
            } else {
                getString(R.string.connect_pending_many, pendingCount)
            }
        }
    }

    private fun handleManualCheck() {
        val origin = Pinning.parseOrigin(addressInput.text?.toString())
        if (origin == null) {
            showError(getString(R.string.err_invalid_address))
            return
        }
        val rawCode = codeInput.text?.toString().orEmpty()
        val code = Pinning.normalizeCode(rawCode)
        if (code == null) {
            showError(getString(if (rawCode.isBlank()) R.string.err_missing_code else R.string.err_bad_code_format))
            return
        }

        setBusy(getString(R.string.connect_checking_cert))
        io.execute {
            try {
                val fp = PinnedTls.fetchServerCertificateFingerprint(origin)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    pendingManualOrigin = origin
                    pendingManualCode = code
                    pendingManualFp = fp
                    fingerprintShort.text = Pinning.formatFingerprintShort(fp)
                    fingerprintFull.text = Pinning.formatFingerprintFull(fp)
                    showFingerprintMode()
                }
            } catch (_: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showManualMode()
                    showError(getString(R.string.err_unreachable))
                }
            }
        }
    }

    private fun handleUpdateAddress() {
        val current = store.loadConnection() ?: run {
            showError(getString(R.string.err_auth_expired))
            return
        }
        val newOrigin = Pinning.parseOrigin(addressInput.text?.toString())
        if (newOrigin == null) {
            showError(getString(R.string.err_invalid_address))
            return
        }

        setBusy(getString(R.string.connect_connecting))
        io.execute {
            try {
                // Verify the server at the new address presents the SAME pinned certificate.
                val client = RecastHttpClient(newOrigin, current.fingerprintHex, current.token)
                val me = client.fetchMe()
                if (!me.belongsTo(current)) {
                    throw HttpStatusException(401, null)
                }
                store.updateOrigin(newOrigin)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    openMainAndFlushPending()
                }
            } catch (e: HttpStatusException) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showManualMode()
                    if (e.statusCode == 401 || e.statusCode == 403) {
                        showError(getString(R.string.err_auth_expired))
                    } else {
                        showError(getString(R.string.err_pair_failed, e.detail ?: "HTTP ${e.statusCode}"))
                    }
                }
            } catch (_: SSLException) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showManualMode()
                    showError(getString(R.string.err_pin_mismatch))
                }
            } catch (_: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showManualMode()
                    showError(getString(R.string.err_unreachable))
                }
            }
        }
    }

    private fun pairWithComputer(
        origin: Origin,
        code: String,
        fingerprintHex: String,
        entryPoint: PairingEntryPoint
    ) {
        setBusy(getString(R.string.connect_connecting))
        val deviceName = buildDeviceName()
        io.execute {
            try {
                val client = RecastHttpClient(origin, fingerprintHex)
                val pair = client.pair(code, deviceName)
                store.saveConnection(
                    ConnectionConfig(
                        origin = origin,
                        fingerprintHex = fingerprintHex,
                        token = pair.token,
                        deviceId = pair.deviceId,
                        deviceName = pair.deviceName.ifBlank { deviceName }
                    )
                )
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    openMainAndFlushPending()
                }
            } catch (e: HttpStatusException) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showPairingRetryDestination(pairingRetryDestination(entryPoint))
                    val msg = if (e.statusCode == 400 || e.statusCode == 401 || e.statusCode == 403 || e.statusCode == 404) {
                        e.detail ?: getString(R.string.err_bad_code)
                    } else {
                        getString(R.string.err_pair_failed, e.detail ?: "HTTP ${e.statusCode}")
                    }
                    showError(msg)
                }
            } catch (_: SSLException) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showPairingRetryDestination(pairingRetryDestination(entryPoint))
                    showError(getString(R.string.err_pin_mismatch))
                }
            } catch (_: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    showPairingRetryDestination(pairingRetryDestination(entryPoint))
                    showError(getString(R.string.err_unreachable))
                }
            }
        }
    }

    private fun showPairingRetryDestination(destination: PairingRetryDestination) {
        when (destination) {
            PairingRetryDestination.SCANNER -> showScanMode()
            PairingRetryDestination.MANUAL_ENTRY -> showManualMode()
        }
    }

    private fun openMainAndFlushPending() {
        val pending = store.getPendingSharedFiles()
        if (pending.isNotEmpty()) {
            try {
                UploadService.startForPendingFiles(this)
            } catch (_: IllegalStateException) {
                // Android refuses a background start (API 31+) when pairing finished while the app was
                // in the background. The files stay saved, and MainActivity offers to send them.
            }
        }
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK
        }
        startActivity(intent)
        finish()
    }

    private fun returnToManualEntry() {
        pendingManualOrigin = null
        pendingManualCode = null
        pendingManualFp = null
        showManualMode()
    }

    private fun showScanMode() {
        screenMode = ScreenMode.SCAN
        busySection.visibility = View.GONE
        manualSection.visibility = View.GONE
        fingerprintSection.visibility = View.GONE
        scanSection.visibility = View.VISIBLE
    }

    private fun showManualMode() {
        screenMode = ScreenMode.MANUAL
        busySection.visibility = View.GONE
        scanSection.visibility = View.GONE
        fingerprintSection.visibility = View.GONE
        manualSection.visibility = View.VISIBLE
    }

    private fun showFingerprintMode() {
        screenMode = ScreenMode.FINGERPRINT
        busySection.visibility = View.GONE
        scanSection.visibility = View.GONE
        manualSection.visibility = View.GONE
        fingerprintSection.visibility = View.VISIBLE
    }

    private fun setBusy(label: String) {
        screenMode = ScreenMode.BUSY
        scanSection.visibility = View.GONE
        manualSection.visibility = View.GONE
        fingerprintSection.visibility = View.GONE
        busyText.text = label
        busySection.visibility = View.VISIBLE
    }

    private fun showError(message: String) {
        errorBanner.text = message
        errorBanner.visibility = View.VISIBLE
    }

    private fun hideError() {
        errorBanner.visibility = View.GONE
    }

    private fun buildDeviceName(): String {
        val manufacturer = Build.MANUFACTURER.orEmpty().trim()
        val model = Build.MODEL.orEmpty().trim()
        val raw = if (model.startsWith(manufacturer, ignoreCase = true)) {
            model
        } else {
            "$manufacturer $model".trim()
        }
        return raw.replaceFirstChar { if (it.isLowerCase()) it.titlecase(Locale.ROOT) else it.toString() }
            .ifBlank { "Android phone" }
            .take(60)
    }

    private fun applyBarAppearance() {
        val night = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !night
            isAppearanceLightNavigationBars = !night
        }
    }

    companion object {
        const val EXTRA_UPDATE_ADDRESS = "update_address"
        const val EXTRA_MESSAGE = "message"
        private const val STATE_UPDATE_ADDRESS = "connect_update_address"
        private const val STATE_SCREEN_MODE = "connect_screen_mode"
        private const val STATE_ADDRESS = "connect_address"
        private const val STATE_CODE = "connect_code"
        private const val STATE_PENDING_HOST = "connect_pending_host"
        private const val STATE_PENDING_PORT = "connect_pending_port"
        private const val STATE_PENDING_CODE = "connect_pending_code"
        private const val STATE_PENDING_FINGERPRINT = "connect_pending_fingerprint"
        private const val STATE_ERROR_TEXT = "connect_error_text"
        private const val STATE_ERROR_VISIBLE = "connect_error_visible"
    }
}
