package app.recast.phone

import android.content.Intent
import android.net.Uri
import android.os.Build

internal object ShareUriFilter {
    fun extractSharedUris(intent: Intent, ownAuthority: String): List<Uri> {
        val result = ArrayList<Uri>()
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(Intent.EXTRA_STREAM)
                }
                if (uri != null) result.add(uri)
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val list = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)
                }
                list?.forEach { if (it != null) result.add(it) }
            }
        }
        intent.clipData?.let { clip ->
            for (index in 0 until clip.itemCount) {
                clip.getItemAt(index).uri?.let(result::add)
            }
        }
        return filter(result, ownAuthority)
    }

    fun filter(uris: List<Uri>, ownAuthority: String): List<Uri> =
        uris.filter { uri ->
            uri.scheme.equals("content", ignoreCase = true) &&
                !uri.authority.equals(ownAuthority, ignoreCase = true)
        }.distinct()
}
