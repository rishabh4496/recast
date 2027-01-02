package app.recast.phone

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.Toast
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.google.zxing.BarcodeFormat
import com.journeyapps.barcodescanner.BarcodeCallback
import com.journeyapps.barcodescanner.BarcodeResult
import com.journeyapps.barcodescanner.DecoratedBarcodeView
import com.journeyapps.barcodescanner.DefaultDecoderFactory

class ScanActivity : AppCompatActivity() {
    private lateinit var barcodeView: DecoratedBarcodeView
    private var handled = false

    private var scanning = false

    private val cameraPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            startScanning()
        } else {
            // Stay here: once "Don't ask again" is chosen, the system never asks again, so the
            // only way to allow the camera is the Settings button. Typing the code stays available.
            showPermissionDenied()
        }
    }

    private val callback = BarcodeCallback { result: BarcodeResult ->
        if (handled) return@BarcodeCallback
        val text = result.text?.trim().orEmpty()
        if (text.isEmpty()) return@BarcodeCallback
        handled = true
        barcodeView.pause()
        setResult(RESULT_OK, Intent().putExtra(EXTRA_QR_TEXT, text))
        finish()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_scan)

        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }

        val overlay = findViewById<LinearLayout>(R.id.scanOverlay)
        ViewCompat.setOnApplyWindowInsetsListener(overlay) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(
                dp(24) + bars.left,
                dp(20),
                dp(24) + bars.right,
                dp(24) + bars.bottom
            )
            insets
        }

        barcodeView = findViewById(R.id.barcodeView)
        barcodeView.barcodeView.decoderFactory = DefaultDecoderFactory(listOf(BarcodeFormat.QR_CODE))
        barcodeView.setStatusText("")

        findViewById<Button>(R.id.scanCancelButton).setOnClickListener {
            setResult(RESULT_CANCELED)
            finish()
        }
        findViewById<Button>(R.id.scanManualButton).setOnClickListener {
            finishWithManual()
        }
        findViewById<Button>(R.id.scanSettingsButton).setOnClickListener {
            openAppSettings()
        }

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startScanning()
        } else {
            cameraPermission.launch(Manifest.permission.CAMERA)
        }
    }

    private fun startScanning() {
        scanning = true
        findViewById<Button>(R.id.scanSettingsButton).visibility = View.GONE
        barcodeView.setStatusText("")
        barcodeView.decodeContinuous(callback)
        barcodeView.resume()
    }

    private fun showPermissionDenied() {
        barcodeView.setStatusText(getString(R.string.scan_permission_denied))
        findViewById<Button>(R.id.scanSettingsButton).visibility = View.VISIBLE
    }

    private fun openAppSettings() {
        val intent = Intent(
            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            Uri.fromParts("package", packageName, null)
        )
        try {
            startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(this, R.string.external_open_failed, Toast.LENGTH_SHORT).show()
        }
    }

    private fun finishWithManual() {
        setResult(RESULT_MANUAL)
        finish()
    }

    override fun onResume() {
        super.onResume()
        if (handled || ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        // Back from Settings with camera access now allowed: start scanning, without asking again.
        if (scanning) barcodeView.resume() else startScanning()
    }

    override fun onPause() {
        barcodeView.pause()
        super.onPause()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        const val EXTRA_QR_TEXT = "qr_text"
        const val RESULT_MANUAL = 42
    }
}
