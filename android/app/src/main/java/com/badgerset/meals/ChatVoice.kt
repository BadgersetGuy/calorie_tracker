package com.badgerset.meals

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.util.UUID

/** Hands-free turns while the chat screen is foregrounded. */
internal class ChatVoice(
    private val context: Context,
    private val transcript: (String) -> Unit,
    private val problem: (String) -> Unit
) : RecognitionListener {
    private val main = Handler(Looper.getMainLooper())
    private var recognizer: SpeechRecognizer? = null
    private var speaker: TextToSpeech? = null
    private var speechReady = false
    private var utterance: String? = null
    private val listenAgain = Runnable { listen() }

    var active by mutableStateOf(false)
        private set
    var status by mutableStateOf("")
        private set

    fun start() {
        if (active) return
        if (!SpeechRecognizer.isRecognitionAvailable(context)) {
            problem("Speech recognition is unavailable on this device. You can still type.")
            return
        }
        try {
            recognizer = SpeechRecognizer.createSpeechRecognizer(context).also { it.setRecognitionListener(this) }
            if (speaker == null) {
                speaker = TextToSpeech(context) { code -> main.post { speechReady = code == TextToSpeech.SUCCESS } }
                speaker?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(id: String?) = Unit
                    override fun onDone(id: String?) { continueAfterSpeech(id) }
                    @Deprecated("Required by Android's TextToSpeech listener")
                    override fun onError(id: String?) { continueAfterSpeech(id) }
                })
            }
            active = true
            listen()
        } catch (_: RuntimeException) {
            fail("Could not start voice chat. Check microphone access or type a message.")
        }
    }

    private fun listen() {
        if (!active) return
        status = "Listening…"
        try {
            recognizer?.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            })
        } catch (_: RuntimeException) {
            fail("Could not start listening. Check microphone access or type a message.")
        }
    }

    private fun scheduleListen() {
        if (!active) return
        main.removeCallbacks(listenAgain)
        main.postDelayed(listenAgain, 500)
    }

    fun waitForReply() {
        if (!active) return
        status = "Working…"
        main.removeCallbacks(listenAgain)
        recognizer?.cancel()
        utterance = null
        speaker?.stop()
    }

    fun speak(text: String) {
        if (!active || status != "Working…") return
        if (!speechReady) {
            scheduleListen()
            return
        }
        status = "Speaking…"
        val id = UUID.randomUUID().toString()
        utterance = id
        if (speaker?.speak(text.take(TextToSpeech.getMaxSpeechInputLength()), TextToSpeech.QUEUE_FLUSH, null, id) != TextToSpeech.SUCCESS) {
            utterance = null
            scheduleListen()
        }
    }

    private fun continueAfterSpeech(id: String?) {
        main.post {
            if (id == utterance) {
                utterance = null
                scheduleListen()
            }
        }
    }

    fun stop() {
        active = false
        status = ""
        utterance = null
        main.removeCallbacks(listenAgain)
        recognizer?.destroy()
        recognizer = null
        speaker?.stop()
    }

    fun close() {
        stop()
        speaker?.shutdown()
        speaker = null
    }

    private fun fail(message: String) {
        stop()
        problem(message)
    }

    override fun onResults(results: Bundle?) {
        if (!active || status != "Listening…") return
        val words = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
        if (words.isNullOrBlank()) {
            scheduleListen()
        } else {
            status = "Working…"
            transcript(words.take(4000))
        }
    }

    override fun onError(error: Int) {
        if (!active || status != "Listening…") return
        when (error) {
            SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> scheduleListen()
            SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> fail("Allow microphone access to use voice chat.")
            else -> fail("Voice recognition stopped. Tap Start voice to reconnect or type a message.")
        }
    }

    override fun onReadyForSpeech(params: Bundle?) = Unit
    override fun onBeginningOfSpeech() = Unit
    override fun onRmsChanged(rmsdB: Float) = Unit
    override fun onBufferReceived(buffer: ByteArray?) = Unit
    override fun onEndOfSpeech() = Unit
    override fun onPartialResults(partialResults: Bundle?) = Unit
    override fun onEvent(eventType: Int, params: Bundle?) = Unit
}
