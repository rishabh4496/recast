package app.recast.phone

/**
 * Sends saved files one request at a time. A file the computer will not take is handed to [onRefused]
 * and the run goes on, so that it cannot hold back the files saved after it. A file is refused either
 * before it is sent, when [accepts] says no, or when the computer answers 400 or 413 to it. Any other failure
 * stops the run; the files not yet sent stay saved.
 *
 * The check comes first because the computer may close the connection as soon as it sees an unsupported
 * name, while the phone is still writing the file. The phone then gets a connection error, not the 400.
 */
internal object PendingSendRun {
    fun <T> run(
        items: List<T>,
        accepts: (T) -> Boolean,
        send: (index: Int, item: T) -> Unit,
        onSent: (T) -> Unit,
        onRefused: (T) -> Unit
    ) {
        for ((index, item) in items.withIndex()) {
            if (!accepts(item)) {
                onRefused(item)
                continue
            }
            try {
                send(index, item)
            } catch (refusal: HttpStatusException) {
                if (refusal.statusCode !in REFUSED_STATUSES) throw refusal
                onRefused(item)
                continue
            }
            onSent(item)
        }
    }

    /** The computer will not take this file: 400, unreadable or unsupported; 413, too large. */
    private val REFUSED_STATUSES = setOf(400, 413)
}
