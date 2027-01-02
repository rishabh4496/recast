package app.recast.phone

import android.Manifest
import android.app.AlertDialog
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Bitmap
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.SslErrorHandler
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.WebStorage
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import java.io.File
import java.util.Locale
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {
    private lateinit var store: SecureStore
    private var pageInsets = Insets.NONE
    private var connection: ConnectionConfig? = null

    private lateinit var rootLayout: FrameLayout
    private lateinit var webView: WebView
    private lateinit var loadingBar: ProgressBar
    private lateinit var fullscreenContainer: FrameLayout
    private lateinit var errorOverlay: ScrollView
    private lateinit var errorContent: LinearLayout
    private lateinit var errorTitle: TextView
    private lateinit var errorBody: TextView
    private lateinit var errorHint: TextView
    private lateinit var retryButton: Button
    private lateinit var changeAddressButton: Button
    private lateinit var bridge: RecastJsBridge

    private var customView: View? = null
    private var customViewCallback: WebChromeClient.CustomViewCallback? = null
    private val updateIo = Executors.newSingleThreadExecutor()
    private var updateCheckRunning = false
    private var launchUpdateCheckStarted = false
    private var pendingUpdateInstall: File? = null
    private var pendingSharesDialog: AlertDialog? = null
    private var forgettingConnection = false

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPhotoUri: Uri? = null
    private var pendingVideoUri: Uri? = null
    private var chooserParamsAwaitingCamera: WebChromeClient.FileChooserParams? = null
    private var toldCameraOff = false   // once is enough; after that, choosing a file goes straight to the files
    // Its own instance: the camera result can arrive before onCreate has set `store`, after a restart.
    private val captureStore by lazy { SecureStore(applicationContext) }
    private var pendingShareRetryDeclined = false   // "Later" was chosen; do not ask again until a new share arrives

    // Asked the first time the page wants a camera option and the app does not have camera access yet.
    private val chooserCameraPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        val params = chooserParamsAwaitingCamera ?: return@registerForActivityResult
        chooserParamsAwaitingCamera = null
        if (granted) {
            openFileChooser(params, allowCamera = true)
        } else {
            showCameraOffDialog(params)
        }
    }

    private var pageDark: Boolean? = null   // what the page says about its theme
    private var mainFrameSslFailed = false
    private var mainFrameLoadFailed = false
    private var renderCrashCount = 0
    private val io = Executors.newSingleThreadExecutor()

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { /* Notifications stay off if declined; app continues normally. */ }

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback
        if (callback == null) {
            // The page that asked for the file is gone: the app was restarted while the camera was open.
            recoverOrphanedCapture(result.resultCode == RESULT_OK)
            return@registerForActivityResult
        }
        filePathCallback = null

        val uris = ArrayList<Uri>()
        if (result.resultCode == RESULT_OK) {
            val data = result.data
            if (data != null) {
                data.clipData?.let { clip ->
                    for (i in 0 until clip.itemCount) {
                        clip.getItemAt(i).uri?.let { uris.add(it) }
                    }
                }
                if (uris.isEmpty()) {
                    data.data?.let { uris.add(it) }
                }
            }
            if (uris.isEmpty()) {
                pendingPhotoUri?.takeIf { fileHasContent(it) }?.let { uris.add(it) }
                pendingVideoUri?.takeIf { fileHasContent(it) }?.let { uris.add(it) }
            }
        }
        pendingPhotoUri = null
        pendingVideoUri = null
        captureStore.clearPendingCapture()
        callback.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)

        store = SecureStore(this)
        val saved = store.loadConnection()
        if (saved == null) {
            openConnectScreen()
            return
        }
        connection = saved

        Notifications.ensureChannels(this)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)

        setContentView(R.layout.activity_main)
        applyBarAppearance()

        rootLayout = findViewById(R.id.mainRoot)
        webView = findViewById(R.id.webView)
        loadingBar = findViewById(R.id.loadingBar)
        fullscreenContainer = findViewById(R.id.fullscreenContainer)
        errorOverlay = findViewById(R.id.errorOverlay)
        errorContent = findViewById(R.id.errorContent)
        errorTitle = findViewById(R.id.errorTitle)
        errorBody = findViewById(R.id.errorBody)
        errorHint = findViewById(R.id.errorHint)
        retryButton = findViewById(R.id.retryButton)
        changeAddressButton = findViewById(R.id.changeAddressButton)

        // Let the WebView run edge-to-edge so env(safe-area-inset-*) works for the web page,
        // while still shrinking above the on-screen keyboard and padding the native error overlay.
        ViewCompat.setOnApplyWindowInsetsListener(rootLayout) { _, insets ->
            val imeBottom = insets.getInsets(WindowInsetsCompat.Type.ime()).bottom
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            rootLayout.setPadding(0, 0, 0, imeBottom)
            errorContent.setPadding(
                dp(28) + bars.left,
                dp(36) + bars.top,
                dp(28) + bars.right,
                dp(36) + bars.bottom
            )
            loadingBar.translationY = bars.top.toFloat()
            // The keyboard covers the navigation bar, and the page ends above the keyboard.
            pageInsets = Insets.of(bars.left, bars.top, bars.right, if (imeBottom > 0) 0 else bars.bottom)
            sendInsets()
            insets
        }

        retryButton.setOnClickListener {
            hideErrorOverlay()
            loadStartPage()
        }
        changeAddressButton.setOnClickListener {
            startActivity(Intent(this, ConnectActivity::class.java).apply {
                putExtra(ConnectActivity.EXTRA_UPDATE_ADDRESS, true)
            })
        }
        findViewById<Button>(R.id.reconnectButton).setOnClickListener {
            forgetAndReconnect()
        }

        configureWebView()
        setupBackNavigation()

        val part = when {
            intent.getBooleanExtra(EXTRA_OPEN_RESULTS, false) -> "#results"
            intent.getBooleanExtra(EXTRA_SHARED, false) -> "#shared"
            else -> ""
        }
        if (savedInstanceState != null && part.isEmpty()) {
            ensureSessionCookie(saved) {
                if (webView.restoreState(savedInstanceState) == null) {
                    loadStartPage(part)
                }
            }
        } else {
            loadStartPage(part)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        launchUpdateCheckStarted = false
        if (intent.getBooleanExtra(EXTRA_SHARED, false)) pendingShareRetryDeclined = false   // new files: ask again
        val latest = store.loadConnection() ?: run {
            openConnectScreen()
            return
        }
        connection = latest
        if (intent.getBooleanExtra(EXTRA_OPEN_RESULTS, false)) {
            loadStartPage("#results")
        } else if (intent.getBooleanExtra(EXTRA_SHARED, false)) {
            webView.evaluateJavascript("window.dispatchEvent(new Event('recast-shared'))", null)
        }
        checkForAppUpdatesOnLaunch()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        applyBarAppearance()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (::webView.isInitialized) {
            webView.saveState(outState)
        }
    }

    override fun onResume() {
        super.onResume()
        if (::webView.isInitialized) {
            webView.onResume()
        }
        resumePendingUpdateInstall()
        maybeOfferPendingShareRetry()
    }

    override fun onPause() {
        if (::webView.isInitialized) {
            webView.onPause()
        }
        super.onPause()
    }

    override fun onDestroy() {
        io.shutdownNow()
        updateIo.shutdownNow()
        if (::bridge.isInitialized) {
            bridge.shutdown()
        }
        if (::webView.isInitialized) {
            webView.removeJavascriptInterface(JS_INTERFACE_NAME)
            (webView.parent as? ViewGroup)?.removeView(webView)
            webView.destroy()
        }
        super.onDestroy()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(webView, false)
        }

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setSupportMultipleWindows(false)
            builtInZoomControls = false
            displayZoomControls = false
            useWideViewPort = true
            loadWithOverviewMode = true
        }

        bridge = RecastJsBridge(
            context = this,
            webView = webView,
            configProvider = { connection },
            onWorkingChanged = { count -> handleWorkingChanged(count) },
            onDisconnected = { forgetAndReconnect(getString(R.string.connect_disconnected_note)) },
            onPageTheme = { dark ->
                pageDark = dark
                applyBarAppearance()
            },
            onNeedNotificationPermission = { maybeAskNotificationPermission() },
            onManageUpdates = { showUpdateSettingsDialog() },
            onKeepCaptures = { paths -> keepCapturesForLater(paths) }
        )
        webView.addJavascriptInterface(bridge, JS_INTERFACE_NAME)

        webView.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            val name = URLUtil.guessFileName(url, contentDisposition, mimeType)
            bridge.saveFromDownloadListener(url, name)
        }

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url.toString()
                val current = connection ?: return true
                if (Pinning.isSameOrigin(url, current.origin)) {
                    return false
                }
                openExternal(request.url)
                return true
            }

            override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
                if (url != null && url.startsWith("https://")) {
                    mainFrameLoadFailed = false
                    mainFrameSslFailed = false
                }
                loadingBar.visibility = View.VISIBLE
            }

            override fun onPageCommitVisible(view: WebView, url: String?) = sendInsets()

            override fun onPageFinished(view: WebView, url: String?) {
                loadingBar.visibility = View.GONE
                sendInsets()
                if (!mainFrameLoadFailed && !mainFrameSslFailed) {
                    renderCrashCount = 0
                    hideErrorOverlay()
                    checkForAppUpdatesOnLaunch()
                }
            }

            override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
                val current = connection
                val cert = error.certificate?.x509Certificate
                val hostMatches = current != null && Pinning.isSameSecureOrigin(error.url, current.origin)
                val pinMatches = current != null && Pinning.verifyPin(cert, current.fingerprintHex)
                if (hostMatches && pinMatches) {
                    handler.proceed()
                } else {
                    handler.cancel()
                    if (current != null && Pinning.isSameSecureOrigin(error.url, current.origin)) {
                        mainFrameSslFailed = true
                        showSslErrorOverlay(current.origin.displayHost)
                    }
                }
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (!request.isForMainFrame) return
                mainFrameLoadFailed = true
                if (!mainFrameSslFailed) {
                    connection?.let { showUnreachableOverlay(it.origin.displayHost) }
                }
            }

            override fun onReceivedHttpError(
                view: WebView,
                request: WebResourceRequest,
                errorResponse: WebResourceResponse
            ) {
                if (!request.isForMainFrame) return
                if (errorResponse.statusCode == 401 || errorResponse.statusCode == 403) {
                    forgetAndReconnect(getString(R.string.err_auth_expired))
                }
            }

            override fun onRenderProcessGone(view: WebView, detail: android.webkit.RenderProcessGoneDetail): Boolean {
                if (view === webView) {
                    recoverWebView(view)
                } else {
                    (view.parent as? ViewGroup)?.removeView(view)
                    view.destroy()
                }
                return true
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView, newProgress: Int) {
                loadingBar.progress = newProgress
                loadingBar.visibility = if (newProgress in 1..99) View.VISIBLE else View.GONE
            }

            override fun onShowFileChooser(
                webView: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                launchFileChooser(fileChooserParams)
                return true
            }

            override fun onShowCustomView(view: View, callback: CustomViewCallback) {
                if (customView != null) {
                    callback.onCustomViewHidden()
                    return
                }
                customView = view
                customViewCallback = callback
                fullscreenContainer.addView(
                    view,
                    FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT
                    )
                )
                fullscreenContainer.visibility = View.VISIBLE
                webView.visibility = View.GONE
                WindowInsetsControllerCompat(window, window.decorView).apply {
                    hide(WindowInsetsCompat.Type.systemBars())
                    systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                }
            }

            override fun onHideCustomView() {
                exitFullscreenVideo()
            }
        }
    }

    /** `part` is what the page shows first: #results, or #shared for the file that was sent last. */
    private fun loadStartPage(part: String = "") {
        val current = connection ?: return
        val target = "${current.origin.baseUrl}/?view=phone$part"
        ensureSessionCookie(current) {
            mainFrameLoadFailed = false
            mainFrameSslFailed = false
            webView.loadUrl(target)
        }
    }

    /**
     * Ensures the `__Host-recast` cookie is present before loading the page (for example right
     * after pairing or after the computer's IP address changed).
     */
    private fun ensureSessionCookie(config: ConnectionConfig, onReady: () -> Unit) {
        val cm = CookieManager.getInstance()
        if (SessionCookie.matches(cm.getCookie(config.origin.baseUrl), config.token)) {
            onReady()
            return
        }
        cm.setCookie(config.origin.baseUrl, SessionCookie.value(config.token)) { accepted ->
            cm.flush()
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (accepted) onReady() else showUnreachableOverlay(config.origin.displayHost)
            }
        }
    }

    private fun launchFileChooser(params: WebChromeClient.FileChooserParams) {
        val hasCamera = ContextCompat.checkSelfPermission(
            this, Manifest.permission.CAMERA
        ) == PackageManager.PERMISSION_GRANTED
        if (pageWantsCameraMedia(params) && !hasCamera && !toldCameraOff) {
            // Ask first. The answer decides whether the camera options appear, or the user is told why they are missing.
            chooserParamsAwaitingCamera = params
            chooserCameraPermission.launch(Manifest.permission.CAMERA)
            return
        }
        openFileChooser(params, allowCamera = hasCamera)
    }

    private fun pageWantsCameraMedia(params: WebChromeClient.FileChooserParams): Boolean {
        val accept = params.acceptTypes?.filter { !it.isNullOrBlank() }.orEmpty()
        return accept.isEmpty() || accept.any {
            it.startsWith("image/") || it.startsWith("video/") || it == "*/*" ||
                it.contains("jpg") || it.contains("png") || it.contains("webp") ||
                it.contains("mp4") || it.contains("webm") || it.contains("mov")
        }
    }

    private fun openFileChooser(params: WebChromeClient.FileChooserParams, allowCamera: Boolean) {
        val allowMultiple = params.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE
        val accept = params.acceptTypes?.filter { !it.isNullOrBlank() }.orEmpty()
        val wantsImage = accept.isEmpty() || accept.any { it.startsWith("image/") || it == "*/*" || it.contains("jpg") || it.contains("png") || it.contains("webp") }
        val wantsVideo = accept.isEmpty() || accept.any { it.startsWith("video/") || it == "*/*" || it.contains("mp4") || it.contains("webm") || it.contains("mov") }

        val contentIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple)
            when {
                accept.size == 1 && accept[0].contains('/') -> type = accept[0]
                wantsImage && wantsVideo -> {
                    type = "*/*"
                    putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("image/*", "video/*"))
                }
                wantsImage -> type = "image/*"
                wantsVideo -> type = "video/*"
                else -> type = "*/*"
            }
        }

        val initialIntents = ArrayList<Intent>()
        pendingPhotoUri = null
        pendingVideoUri = null
        var photoPath: String? = null
        var videoPath: String? = null
        if (wantsImage && allowCamera) {
            createTempMedia("photo_", ".jpg")?.let { (file, uri) ->
                val photoIntent = Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
                    putExtra(MediaStore.EXTRA_OUTPUT, uri)
                    addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                if (photoIntent.resolveActivity(packageManager) != null) {
                    pendingPhotoUri = uri
                    photoPath = file.absolutePath
                    initialIntents.add(photoIntent)
                }
            }
        }
        if (wantsVideo && allowCamera) {
            createTempMedia("video_", ".mp4")?.let { (file, uri) ->
                val videoIntent = Intent(MediaStore.ACTION_VIDEO_CAPTURE).apply {
                    putExtra(MediaStore.EXTRA_OUTPUT, uri)
                    addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                if (videoIntent.resolveActivity(packageManager) != null) {
                    pendingVideoUri = uri
                    videoPath = file.absolutePath
                    initialIntents.add(videoIntent)
                }
            }
        }
        captureStore.savePendingCapture(photoPath, videoPath)

        val chooser = Intent.createChooser(contentIntent, getString(R.string.chooser_title)).apply {
            if (initialIntents.isNotEmpty()) {
                putExtra(Intent.EXTRA_INITIAL_INTENTS, initialIntents.toTypedArray())
            }
        }

        try {
            fileChooserLauncher.launch(chooser)
        } catch (_: ActivityNotFoundException) {
            filePathCallback?.onReceiveValue(null)
            filePathCallback = null
        } catch (_: SecurityException) {
            filePathCallback?.onReceiveValue(null)
            filePathCallback = null
        }
    }

    /**
     * The page asked for photos or videos but camera access was refused. Say why the camera
     * option is missing and how to turn it on, and still let the user pick existing files.
     */
    private fun showCameraOffDialog(params: WebChromeClient.FileChooserParams) {
        if (isFinishing || isDestroyed) {
            cancelFileChooser()
            return
        }
        toldCameraOff = true
        AlertDialog.Builder(this)
            .setTitle(R.string.camera_off_title)
            .setMessage(R.string.camera_off_message)
            .setPositiveButton(R.string.camera_off_settings) { _, _ ->
                cancelFileChooser()
                openAppSettings()
            }
            .setNegativeButton(R.string.camera_off_files_only) { _, _ ->
                openFileChooser(params, allowCamera = false)
            }
            .setOnCancelListener { cancelFileChooser() }
            .show()
    }

    private fun cancelFileChooser() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        pendingPhotoUri = null
        pendingVideoUri = null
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

    private fun createTempMedia(prefix: String, extension: String): Pair<File, Uri>? = try {
        val dir = File(cacheDir, "camera").apply { mkdirs() }
        val file = File.createTempFile(prefix, extension, dir)
        file to FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
    } catch (_: Exception) {
        null
    }

    /**
     * The WebView that asked for the file is gone, so the capture cannot be handed to it. The
     * photo or video is kept in the pending-share folder instead, and "Files waiting to send" offers it.
     * Picks from the gallery in the same situation are not recovered here.
     */
    private fun recoverOrphanedCapture(resultOk: Boolean) {
        val paths = captureStore.loadPendingCapturePaths()
        captureStore.clearPendingCapture()
        if (!resultOk) return
        keepCapturesForLater(CaptureRecovery.capturesWithContent(paths) { File(it).length() })
    }

    /** Moves camera captures into the pending-share folder, so that "Files waiting to send" offers them. */
    private fun keepCapturesForLater(captures: List<String>) {
        if (captures.isEmpty()) return
        io.execute {
            val dir = captureStore.pendingShareDir()
            val saved = captures.count { path ->
                val file = File(path)
                try {
                    PendingShareFiles.copyAtomically(dir, "capture_${System.currentTimeMillis()}_${file.name}") { output ->
                        file.inputStream().use { it.copyTo(output, RecastHttpClient.BUFFER_SIZE) }
                    }
                    file.delete()
                    true
                } catch (_: Exception) {
                    false
                }
            }
            if (saved > 0) {
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) maybeOfferPendingShareRetry()
                }
            }
        }
    }

    private fun fileHasContent(uri: Uri): Boolean = try {
        contentResolver.openAssetFileDescriptor(uri, "r")?.use { it.length > 0 } ?: false
    } catch (_: Exception) {
        false
    }

    private fun exitFullscreenVideo() {
        val view = customView ?: return
        customView = null
        fullscreenContainer.removeView(view)
        fullscreenContainer.visibility = View.GONE
        webView.visibility = View.VISIBLE
        customViewCallback?.onCustomViewHidden()
        customViewCallback = null
        WindowInsetsControllerCompat(window, window.decorView).apply {
            show(WindowInsetsCompat.Type.systemBars())
        }
        applyBarAppearance()
    }

    private fun setupBackNavigation() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    customView != null -> exitFullscreenVideo()
                    errorOverlay.visibility != View.VISIBLE && webView.canGoBack() -> webView.goBack()
                    else -> {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })
    }

    private fun handleWorkingChanged(count: Int) {
        if (count > 0) {
            maybeAskNotificationPermission()
            JobMonitorService.start(this)
        } else if (lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
            JobMonitorService.stop(this)    // the page itself says that it is done
        } else {
            JobMonitorService.checkNow(this)
        }
    }

    private fun maybeAskNotificationPermission() {
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && !Notifications.hasNotificationPermission(this)) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    private fun checkForAppUpdatesOnLaunch() {
        if (launchUpdateCheckStarted || isFinishing || isDestroyed) return
        launchUpdateCheckStarted = true
        val token = store.loadGitHubToken()
        if (token.isNullOrBlank()) return
        checkForAppUpdates(token, manual = false)
    }

    private fun showUpdateSettingsDialog() {
        if (store.loadGitHubToken().isNullOrBlank()) {
            showGitHubTokenDialog()
            return
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.update_settings_title)
            .setItems(resources.getStringArray(R.array.update_settings_actions)) { _, which ->
                when (which) {
                    0 -> store.loadGitHubToken()?.let { checkForAppUpdates(it, manual = true) }
                    1 -> showGitHubTokenDialog()
                    2 -> AlertDialog.Builder(this)
                        .setTitle(R.string.update_remove_title)
                        .setMessage(R.string.update_remove_message)
                        .setNegativeButton(R.string.cancel, null)
                        .setPositiveButton(R.string.update_remove_button) { _, _ -> store.clearGitHubToken() }
                        .show()
                }
            }
            .setNegativeButton(R.string.close, null)
            .show()
    }

    private fun showGitHubTokenDialog() {
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(4), dp(24), 0)
        }
        content.addView(TextView(this).apply {
            text = getString(R.string.update_token_help)
            textSize = 14f
        })
        val input = EditText(this).apply {
            hint = getString(R.string.update_token_hint)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setSingleLine(true)
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            setTextIsSelectable(false)
        }
        content.addView(input, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = dp(12)
        })
        val status = TextView(this).apply {
            visibility = View.GONE
            textSize = 13f
            setPadding(0, dp(8), 0, 0)
        }
        content.addView(status)

        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.update_token_title)
            .setView(content)
            .setNegativeButton(R.string.cancel, null)
            .setNeutralButton(R.string.update_create_token) { _, _ -> openExternal(Uri.parse(GITHUB_TOKEN_SETTINGS_URL)) }
            .setPositiveButton(R.string.update_check_save, null)
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val token = input.text.toString().trim()
                if (token.isBlank()) {
                    status.setText(R.string.update_token_required)
                    status.visibility = View.VISIBLE
                    return@setOnClickListener
                }
                val button = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
                button.isEnabled = false
                status.setText(R.string.update_checking_access)
                status.visibility = View.VISIBLE
                updateIo.execute {
                    val result = runCatching { GitHubUpdater(this).check(token) }
                    runOnUiThread {
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        button.isEnabled = true
                        val update = result.getOrNull()
                        if (result.isFailure) {
                            status.text = result.exceptionOrNull()?.message ?: getString(R.string.update_check_failed)
                            status.visibility = View.VISIBLE
                            return@runOnUiThread
                        }
                        try {
                            store.saveGitHubToken(token)
                        } catch (error: Exception) {
                            status.text = error.message ?: getString(R.string.update_check_failed)
                            status.visibility = View.VISIBLE
                            return@runOnUiThread
                        }
                        store.dismissUpdateSetup()
                        dialog.dismiss()
                        if (update != null) {
                            showAvailableUpdate(update)
                        } else {
                            Toast.makeText(this, R.string.update_checks_enabled, Toast.LENGTH_LONG).show()
                        }
                    }
                }
            }
        }
        dialog.show()
        input.requestFocus()
    }

    private fun checkForAppUpdates(token: String, manual: Boolean) {
        if (updateCheckRunning) {
            if (manual) Toast.makeText(this, R.string.update_check_running, Toast.LENGTH_SHORT).show()
            return
        }
        updateCheckRunning = true
        updateIo.execute {
            val result = runCatching { GitHubUpdater(this).check(token) }
            runOnUiThread {
                updateCheckRunning = false
                if (isFinishing || isDestroyed) return@runOnUiThread
                val update = result.getOrNull()
                if (result.isFailure) {
                    val error = result.exceptionOrNull()?.message ?: getString(R.string.update_check_error)
                    if (manual || error.startsWith("GitHub rejected") || error.startsWith("GitHub denied")) {
                        AlertDialog.Builder(this)
                            .setTitle(R.string.update_check_failed_title)
                            .setMessage(error)
                            .setPositiveButton(R.string.update_change_token) { _, _ -> showGitHubTokenDialog() }
                            .setNegativeButton(R.string.close, null)
                            .show()
                    }
                    return@runOnUiThread
                }
                if (update == null) {
                    if (manual) Toast.makeText(this, R.string.update_up_to_date, Toast.LENGTH_LONG).show()
                } else {
                    showAvailableUpdate(update)
                }
            }
        }
    }

    private fun showAvailableUpdate(update: RecastReleaseUpdate) {
        val notes = update.releaseNotes.trim().take(1400)
        val detail = buildString {
            append(getString(R.string.update_available_message, update.versionName, BuildConfig.VERSION_NAME))
            if (notes.isNotBlank()) append("\n\n").append(notes)
            append("\n\n").append(getString(R.string.update_available_security))
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.update_available_title)
            .setMessage(detail)
            .setPositiveButton(R.string.update_download_button) { _, _ -> downloadAndInstallUpdate(update) }
            .setNegativeButton(R.string.later, null)
            .show()
    }

    private fun downloadAndInstallUpdate(update: RecastReleaseUpdate) {
        val token = store.loadGitHubToken()
        if (token.isNullOrBlank()) {
            showGitHubTokenDialog()
            return
        }
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(4), dp(24), dp(8))
        }
        val label = TextView(this).apply { text = getString(R.string.update_downloading, update.assetName); textSize = 14f }
        val progress = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply { max = 1000 }
        content.addView(label)
        content.addView(progress, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(8)).apply { topMargin = dp(12) })
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.update_downloading_title)
            .setView(content)
            .setCancelable(false)
            .create()
        dialog.show()
        updateIo.execute {
            val result = runCatching {
                val updater = GitHubUpdater(this)
                var lastNotifyMs = 0L
                val file = updater.download(update, token) { copied, total ->
                    val now = System.currentTimeMillis()
                    if (copied < total && now - lastNotifyMs < 200L) return@download
                    lastNotifyMs = now
                    runOnUiThread {
                        if (dialog.isShowing) {
                            progress.progress = ((copied * 1000L) / total.coerceAtLeast(1L)).toInt().coerceIn(0, 1000)
                            label.text = getString(
                                R.string.update_downloading_percent,
                                update.assetName,
                                ((copied * 100L) / total.coerceAtLeast(1L)).toInt()
                            )
                        }
                    }
                }
                val downloaded = updater.inspectApk(file)
                val installed = updater.installedMetadata()
                if (downloaded.versionName != update.versionName) throw IllegalStateException(getString(R.string.update_wrong_version))
                if (downloaded.versionCode <= installed.versionCode) throw IllegalStateException(getString(R.string.update_not_newer))
                if (downloaded.signerDigests.isEmpty() || downloaded.signerDigests != installed.signerDigests) {
                    throw IllegalStateException(getString(R.string.update_signer_mismatch))
                }
                file
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                dialog.dismiss()
                val file = result.getOrNull()
                if (file == null) {
                    AlertDialog.Builder(this)
                        .setTitle(R.string.update_download_failed_title)
                        .setMessage(result.exceptionOrNull()?.message ?: getString(R.string.update_download_failed))
                        .setPositiveButton(R.string.close, null)
                        .show()
                } else {
                    installDownloadedUpdate(file)
                }
            }
        }
    }

    private fun installDownloadedUpdate(file: File) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !packageManager.canRequestPackageInstalls()) {
            pendingUpdateInstall = file
            store.savePendingUpdateApk(file.absolutePath)
            AlertDialog.Builder(this)
                .setTitle(R.string.update_install_access_title)
                .setMessage(R.string.update_install_access_message)
                .setPositiveButton(R.string.update_open_install_access) { _, _ ->
                    val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
                    startActivity(intent)
                }
                .setNegativeButton(R.string.later) { _, _ ->
                    pendingUpdateInstall = null
                    store.savePendingUpdateApk(null)
                }
                .show()
            return
        }
        launchPackageInstaller(file)
    }

    private fun resumePendingUpdateInstall() {
        val file = pendingUpdateInstall ?: store.loadPendingUpdateApk()?.also { pendingUpdateInstall = it } ?: return
        if (!file.isFile || !GitHubUpdatePolicy.isConfinedUpdateFile(cacheDir, file)) {
            pendingUpdateInstall = null
            store.savePendingUpdateApk(null)
            return
        }
        io.execute {
            val valid = try {
                val updater = GitHubUpdater(this)
                val downloaded = updater.inspectApk(file)
                val installed = updater.installedMetadata()
                downloaded.versionCode > installed.versionCode && GitHubUpdatePolicy.signerMatches(downloaded, installed)
            } catch (_: Exception) {
                false
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (!valid) {
                    file.delete()
                    pendingUpdateInstall = null
                    store.savePendingUpdateApk(null)
                    Toast.makeText(this, R.string.update_cached_invalid, Toast.LENGTH_LONG).show()
                    return@runOnUiThread
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && packageManager.canRequestPackageInstalls()) {
                    pendingUpdateInstall = null
                    store.savePendingUpdateApk(null)
                    launchPackageInstaller(file)
                }
            }
        }
    }

    private fun launchPackageInstaller(file: File) {
        try {
            pendingUpdateInstall = null
            store.savePendingUpdateApk(null)
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
            val install = Intent(Intent.ACTION_INSTALL_PACKAGE).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                putExtra(Intent.EXTRA_NOT_UNKNOWN_SOURCE, true)
                putExtra(Intent.EXTRA_RETURN_RESULT, false)
            }
            startActivity(install)
        } catch (error: Exception) {
            AlertDialog.Builder(this)
                .setTitle(R.string.update_installer_failed_title)
                .setMessage(packageInstallerFailureMessage(error.message))
                .setPositiveButton(R.string.close, null)
                .show()
        }
    }

    private fun showUnreachableOverlay(displayHost: String) {
        errorTitle.setText(R.string.unreachable_title)
        errorBody.text = getString(R.string.unreachable_body, displayHost)
        errorHint.visibility = View.VISIBLE
        retryButton.visibility = View.VISIBLE
        changeAddressButton.visibility = View.VISIBLE
        errorOverlay.visibility = View.VISIBLE
        applyBarAppearance()
    }

    private fun showSslErrorOverlay(displayHost: String) {
        errorTitle.setText(R.string.unreachable_ssl_title)
        errorBody.text = getString(R.string.unreachable_ssl_body, displayHost)
        errorHint.visibility = View.GONE
        retryButton.visibility = View.GONE
        changeAddressButton.visibility = View.GONE
        errorOverlay.visibility = View.VISIBLE
        applyBarAppearance()
    }

    private fun hideErrorOverlay() {
        errorOverlay.visibility = View.GONE
        applyBarAppearance()
    }

    private fun forgetAndReconnect(message: String? = null) {
        if (forgettingConnection) return
        forgettingConnection = true
        JobMonitorService.stop(this)
        store.clearConnection()
        connection = null
        if (::webView.isInitialized) {
            webView.clearCache(true)
            webView.clearHistory()
            webView.clearFormData()
        }
        WebStorage.getInstance().deleteAllData()
        File(cacheDir, "shared").deleteRecursively()
        File(cacheDir, "camera").deleteRecursively()
        CookieManager.getInstance().removeAllCookies {
            CookieManager.getInstance().flush()
            runOnUiThread {
                if (!isFinishing && !isDestroyed) openConnectScreen(message)
            }
        }
    }

    private fun openConnectScreen(message: String? = null) {
        val intent = Intent(this, ConnectActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK
            if (!message.isNullOrBlank()) {
                putExtra(ConnectActivity.EXTRA_MESSAGE, message)
            }
        }
        startActivity(intent)
        finish()
    }

    private fun openExternal(uri: Uri) {
        if (uri.scheme?.lowercase(Locale.ROOT) !in setOf("http", "https")) return
        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            addCategory(Intent.CATEGORY_BROWSABLE)
        }
        try {
            startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(this, R.string.external_open_failed, Toast.LENGTH_SHORT).show()
        }
    }

    private fun recoverWebView(crashed: WebView) {
        if (customView != null) exitFullscreenVideo()
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        if (::bridge.isInitialized) bridge.shutdown()
        crashed.removeJavascriptInterface(JS_INTERFACE_NAME)
        val parent = (crashed.parent as? ViewGroup) ?: rootLayout
        val childIndex = parent.indexOfChild(crashed)
        val index = if (childIndex >= 0) childIndex else 0
        val layoutParams = crashed.layoutParams
        parent.removeView(crashed)
        crashed.destroy()

        val replacement = WebView(this).apply {
            id = R.id.webView
        }
        webView = replacement
        parent.addView(
            replacement,
            index.coerceAtLeast(0),
            layoutParams ?: FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
        configureWebView()
        renderCrashCount++
        if (renderCrashCount > 2) {
            connection?.let { showUnreachableOverlay(it.origin.displayHost) }
            return
        }
        hideErrorOverlay()
        loadStartPage()
    }

    private fun maybeOfferPendingShareRetry() {
        if (isFinishing || isDestroyed) return
        val dialogShowing = pendingSharesDialog?.isShowing == true
        val count = if (dialogShowing) 0 else store.getPendingSharedFiles().size
        if (!PendingShareRetryPolicy.shouldOffer(
                count,
                UploadService.isPendingFilesUploadActive(),
                dialogShowing,
                pendingShareRetryDeclined
            )
        ) return
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.pending_share_retry_title)
            .setMessage(resources.getQuantityString(R.plurals.pending_share_retry_message, count, count))
            .setPositiveButton(R.string.pending_share_retry_send) { _, _ ->
                try {
                    UploadService.startForPendingFiles(this)
                } catch (_: IllegalStateException) {
                    Toast.makeText(this, R.string.pending_share_retry_failed, Toast.LENGTH_LONG).show()
                }
            }
            .setNegativeButton(R.string.pending_share_retry_later) { _, _ -> pendingShareRetryDeclined = true }
            .setOnCancelListener { pendingShareRetryDeclined = true }
            .create()
        pendingSharesDialog = dialog
        dialog.setOnDismissListener {
            if (pendingSharesDialog === dialog) pendingSharesDialog = null
        }
        dialog.show()
    }

    /** Follows the page while it shows, and the phone while one of our own screens does. */
    private fun applyBarAppearance() {
        val phoneDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        val night = pageDark?.takeIf { errorOverlay.visibility != View.VISIBLE } ?: phoneDark
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !night
            isAppearanceLightNavigationBars = !night
        }
    }

    /** Tells the page how much room the status and navigation bars take. */
    private fun sendInsets() {
        val density = resources.displayMetrics.density
        val sides = listOf("left" to pageInsets.left, "top" to pageInsets.top, "right" to pageInsets.right, "bottom" to pageInsets.bottom)
        // Round up: truncation can leave a one-pixel strip under a system bar on densities
        // that do not map the physical inset to a whole CSS pixel.
        val calls = sides.joinToString("") { (side, size) ->
            val cssPixels = kotlin.math.ceil(size / density).toInt()
            "s.setProperty('--inset-$side','${cssPixels}px');"
        }
        webView.evaluateJavascript("(()=>{const s=document.documentElement.style;$calls})()", null)
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        const val EXTRA_OPEN_RESULTS = "open_results"
        const val EXTRA_SHARED = "shared"       // files were just sent to the computer
        private const val JS_INTERFACE_NAME = "RecastApp"
        private const val GITHUB_TOKEN_SETTINGS_URL = "https://github.com/settings/personal-access-tokens/new"
    }
}
