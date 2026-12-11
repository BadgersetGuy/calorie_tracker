package com.badgerset.meals

import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Mic
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import org.json.JSONObject

@Composable
fun ChatScreen(vm: MealViewModel) {
    val context = LocalContext.current
    val view = LocalView.current
    val owner = LocalLifecycleOwner.current
    val list = rememberLazyListState()
    var input by rememberSaveable { mutableStateOf("") }
    var photo by remember { mutableStateOf<Uri?>(null) }
    var voiceError by remember { mutableStateOf<String?>(null) }
    var showDrafts by rememberSaveable { mutableStateOf(false) }
    val voiceSend by rememberUpdatedState<(String) -> Unit>({ words ->
        vm.sendChat(words, photo)
        photo = null
    })
    val voice = remember(context) { ChatVoice(context, { voiceSend(it) }, { voiceError = it }) }
    val microphone = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { allowed ->
        if (allowed && !vm.busy) voice.start()
        else if (!allowed) voiceError = "Microphone permission is needed for voice. You can still type."
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri -> if (uri != null) photo = uri }

    DisposableEffect(owner, voice) {
        val observer = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_PAUSE) voice.stop() }
        owner.lifecycle.addObserver(observer)
        onDispose {
            owner.lifecycle.removeObserver(observer)
            voice.close()
        }
    }
    DisposableEffect(view, voice.active) {
        val wasKeepingScreenOn = view.keepScreenOn
        if (voice.active) view.keepScreenOn = true
        onDispose { view.keepScreenOn = wasKeepingScreenOn }
    }
    BackHandler { if (!vm.busy) vm.closeChat() }

    LaunchedEffect(vm.chatMessages, vm.busy, vm.error) {
        if (vm.chatMessages.isNotEmpty()) list.scrollToItem(vm.chatMessages.lastIndex)
        if (!vm.busy) {
            if (vm.error != null) voice.stop()
            else vm.chatMessages.lastOrNull()?.takeIf { it.role == "assistant" }?.let { voice.speak(it.text) }
        }
    }

    Column(Modifier.fillMaxSize().imePadding().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (vm.cookingDrafts.isNotEmpty()) {
            TextButton(onClick = { showDrafts = !showDrafts }) {
                Text(if (showDrafts) "Hide cooking drafts" else "Cooking drafts (${vm.cookingDrafts.size})")
            }
            if (showDrafts) {
                LazyColumn(Modifier.fillMaxWidth().heightIn(max = 180.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    items(vm.cookingDrafts, key = { it.getString("id") }) { CookingCard(it) }
                }
            }
        }

        LazyColumn(Modifier.weight(1f).fillMaxWidth(), state = list,
            contentPadding = PaddingValues(vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (vm.chatMessages.isEmpty()) {
                item {
                    Text("Cook something or ask about your diary", style = MaterialTheme.typography.titleLarge)
                    Spacer(Modifier.height(6.dp))
                    Text("Try “I’m making pasta. I added 50 g of butter and 150 g of cheese.”")
                }
            }
            items(vm.chatMessages) { entry ->
                val fromYou = entry.role == "user"
                Column(Modifier.fillMaxWidth(), horizontalAlignment = if (fromYou) Alignment.End else Alignment.Start) {
                    Surface(color = if (fromYou) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainer,
                        shape = MaterialTheme.shapes.large, modifier = Modifier.fillMaxWidth(0.9f)) {
                        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(if (fromYou) "You" else "ChatGPT", style = MaterialTheme.typography.labelMedium)
                            if (entry.hasAttachment) Text("Photo attached", style = MaterialTheme.typography.labelSmall)
                            Text(entry.text)
                            entry.photoMealId?.let { id ->
                                RemoteMealPhoto(vm, id, true, Modifier.size(144.dp), preview = true)
                                TextButton(onClick = { voice.stop(); vm.openMeal(JSONObject().put("id", id)) }, enabled = !vm.busy) {
                                    Text("Open meal")
                                }
                            }
                        }
                    }
                }
            }
        }

        voiceError?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        if (photo != null) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Photo attached", Modifier.weight(1f))
                IconButton(onClick = { photo = null }, enabled = !vm.busy) { Icon(Icons.Outlined.Close, "Remove photo") }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = { voice.stop(); picker.launch("image/*") }, enabled = !vm.busy) {
                Icon(Icons.Outlined.AttachFile, "Attach photo")
            }
            OutlinedTextField(input, { if (it.length <= 4000) input = it }, Modifier.weight(1f),
                label = { Text("Message") }, maxLines = 4, enabled = !vm.busy)
            IconButton(onClick = {
                voice.waitForReply()
                vm.sendChat(input, photo)
                input = ""
                photo = null
            }, enabled = !vm.busy && (input.isNotBlank() || photo != null)) { Icon(Icons.AutoMirrored.Outlined.Send, "Send message") }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
            modifier = Modifier.padding(bottom = 8.dp)) {
            OutlinedButton(onClick = {
                voiceError = null
                if (voice.active) voice.stop()
                else if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) voice.start()
                else microphone.launch(Manifest.permission.RECORD_AUDIO)
            }, enabled = voice.active || !vm.busy) {
                Icon(if (voice.active) Icons.Outlined.Stop else Icons.Outlined.Mic, null)
                Spacer(Modifier.width(6.dp))
                Text(if (voice.active) "Stop voice" else "Start voice")
            }
            if (voice.active) Text(voice.status, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun CookingCard(draft: JSONObject) {
    val cooking = draft.getJSONObject("cooking")
    val items = cooking.getJSONArray("ingredients").objects()
    val quantities = items.joinToString(" · ") { ingredient ->
        val amount = ingredient.optString("amount").removeSuffix(".0")
        val unit = ingredient.optString("unit")
        if (ingredient.isNull("amount")) ingredient.getString("name")
        else listOf(amount, unit, ingredient.getString("name")).filter { it.isNotBlank() }.joinToString(" ")
    }
    Surface(color = MaterialTheme.colorScheme.surfaceContainer, shape = MaterialTheme.shapes.medium) {
        Column(Modifier.fillMaxWidth().padding(10.dp)) {
            Text(cooking.getString("name"), style = MaterialTheme.typography.titleSmall)
            Text(quantities.ifBlank { "Waiting for ingredients" }, style = MaterialTheme.typography.bodySmall)
        }
    }
}
