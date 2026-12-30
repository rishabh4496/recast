package app.recast.phone

internal fun packageInstallerFailureMessage(errorMessage: String?): String =
    errorMessage?.takeIf { it.isNotBlank() }
        ?: "Could not open Android installer. Try the update again from Recast Settings."
