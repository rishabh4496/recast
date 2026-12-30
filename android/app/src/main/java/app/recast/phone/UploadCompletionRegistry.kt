package app.recast.phone

internal object UploadCompletionRegistry {
    private data class Result(val success: Boolean, val error: String?)

    private val lock = Any()
    private val listeners = mutableMapOf<String, MutableSet<(String, Boolean, String?) -> Unit>>()
    private val completed = LinkedHashMap<String, Result>()

    fun addListener(requestId: String, listener: (String, Boolean, String?) -> Unit) {
        val result = synchronized(lock) {
            completed.remove(requestId) ?: run {
                listeners.getOrPut(requestId) { mutableSetOf() }.add(listener)
                null
            }
        }
        result?.let { listener(requestId, it.success, it.error) }
    }

    fun removeListener(requestId: String, listener: (String, Boolean, String?) -> Unit) {
        synchronized(lock) {
            listeners[requestId]?.let { requestListeners ->
                requestListeners.remove(listener)
                if (requestListeners.isEmpty()) listeners.remove(requestId)
            }
        }
    }

    fun complete(requestId: String, success: Boolean, error: String?) {
        val requestListeners = synchronized(lock) {
            val current = listeners.remove(requestId).orEmpty().toList()
            completed[requestId] = Result(success, error)
            while (completed.size > MAX_REMEMBERED_RESULTS) {
                completed.remove(completed.keys.first())
            }
            current
        }
        requestListeners.forEach { it(requestId, success, error) }
    }

    private const val MAX_REMEMBERED_RESULTS = 64
}
