import { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, AppState, FlatList, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet,
  Text, TextInput, View } from 'react-native';
import { StatusBar } from 'react-native';
import { NavigationContainer, usePreventRemove } from '@react-navigation/native';
import { createNativeStackNavigator, type NativeStackScreenProps } from '@react-navigation/native-stack';
import { SafeAreaView } from 'react-native-safe-area-context';
import { AudioSession } from '@livekit/react-native';
import { permissions } from '@livekit/react-native-webrtc';
import { RemoteAudioTrack, Room, RoomEvent, type RoomEventCallbacks } from 'livekit-client';
import { VoiceApi, type Identity, type CallMode, type CallSnapshot, type CallHistoryItem, type CallTurn, type ResolutionSummary } from './src/api';
import { CallController, type CallState } from './src/call';
import { ReplyAudioGuard, roomMedia } from './src/media';

const colors = {
  background: '#F6F7F4', ink: '#182B29', secondary: '#536965', accent: '#146B5B',
  white: '#FFFFFF', border: '#CCDAD4', error: '#9B352E', light: '#E4F2EC',
};
type Routes = { SignIn: undefined; Home: undefined; Call: { mode: CallMode }; History: undefined; CallDetail: { sessionId: string } };
const Stack = createNativeStackNavigator<Routes>();

type Auth = { api: VoiceApi; identity: Identity };

function Button({ title, onPress, disabled = false, secondary = false, danger = false }: {
  title: string; onPress: () => void; disabled?: boolean; secondary?: boolean; danger?: boolean;
}) {
  return <Pressable accessibilityRole="button" accessibilityState={{ disabled }} onPress={onPress}
    disabled={disabled} style={({ pressed }) => [styles.button, secondary && styles.secondaryButton,
      danger && styles.dangerButton, (pressed || disabled) && styles.dimmed]}>
    <Text style={[styles.buttonText, secondary && styles.secondaryText]}>{title}</Text>
  </Pressable>;
}

function SignIn({ onSignedIn }: { onSignedIn: (auth: Auth) => void }) {
  const [tenant, setTenant] = useState('commerce');
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);

  async function submit() {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      const api = new VoiceApi(tenant.trim(), token.trim());
      const identity = await api.identity();
      setToken('');
      onSignedIn({ api, identity });
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Sign-in failed.');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return <SafeAreaView style={styles.safe}>
    <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={styles.page}>
      <Text style={styles.brand}>VoiceResolve</Text>
      <Text style={styles.eyebrow}>LOCAL VOICE SUPPORT</Text>
      <Text style={styles.heading}>Sign in</Text>
      <Text style={styles.body}>Connect to your tenant with your development access token.</Text>
      <View style={styles.card}>
        <Text style={styles.label}>Tenant</Text>
        <TextInput accessibilityLabel="Tenant" value={tenant} onChangeText={setTenant}
          editable={!busy} autoCapitalize="none" autoCorrect={false} style={styles.input} />
        <Text style={styles.label}>Access token</Text>
        <TextInput accessibilityLabel="Access token" value={token} onChangeText={setToken}
          editable={!busy} secureTextEntry autoCapitalize="none" autoCorrect={false}
          placeholder="Paste your access token" placeholderTextColor={colors.secondary} style={styles.input}
          onSubmitEditing={() => void submit()} />
        {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
        <Button title={busy ? 'Signing in…' : 'Sign in'} onPress={() => void submit()} disabled={busy || !token.trim()} />
      </View>
    </KeyboardAvoidingView>
  </SafeAreaView>;
}

function Home({ auth, onSignOut, navigation }: { auth: Auth; onSignOut: () => void;
  navigation: NativeStackScreenProps<Routes, 'Home'>['navigation']; }) {
  return <SafeAreaView edges={['bottom']} style={styles.safe}>
    <ScrollView contentContainerStyle={styles.page}>
      <Text style={styles.eyebrow}>SIGNED IN</Text>
      <Text style={styles.heading}>Voice support</Text>
      <View style={styles.card}>
        <Text style={styles.label}>Tenant</Text><Text style={styles.value}>{auth.identity.tenant_id}</Text>
        <Text style={styles.label}>Account</Text><Text style={styles.value}>{auth.identity.principal_id}</Text>
        <Text style={styles.body}>{auth.identity.role}</Text>
      </View>
      <Text style={styles.body}>Look up your orders, payments and refunds using your authenticated account.</Text>
      <Button title="Business support call" onPress={() => navigation.navigate('Call', { mode: 'business' })} />
      <Button title="General voice call" secondary onPress={() => navigation.navigate('Call', { mode: 'conversation' })} />
      <Button title="Call history" secondary onPress={() => navigation.navigate('History')} />
      <Button title="Sign out" secondary onPress={onSignOut} />
    </ScrollView>
  </SafeAreaView>;
}

const outcomeLabels: Record<ResolutionSummary['outcome'], string> = {
  verified_answer: 'Verified answer', answered: 'Agent answered', needs_follow_up: 'Follow-up needed', no_conversation: 'No conversation',
};

function businessLabel(result: NonNullable<CallTurn['business']>) {
  if (result.status === 'answered') return result.reference
    ? `Verified ${result.reference}${result.record_status ? ` · ${result.record_status}` : ''}` : 'Verified business answer';
  if (result.status === 'clarification_required') return 'More information needed';
  if (result.status === 'confirmation_required') return 'Confirmation required';
  if (result.status === 'denied') return 'Request denied';
  return 'Further support needed';
}

function Summary({ summary, saved }: { summary: ResolutionSummary; saved?: boolean | null }) {
  return <View style={styles.summary}>
    <Text style={styles.label}>Resolution summary</Text>
    <Text style={styles.value}>{outcomeLabels[summary.outcome]}</Text>
    <Text style={styles.body}>{summary.completed_turns} answered · {summary.interrupted_turns} interrupted · {summary.failed_turns + summary.incomplete_turns} incomplete</Text>
    {summary.last_request ? <Text style={styles.body}>Last request: {summary.last_request}</Text> : null}
    {summary.last_reply ? <Text style={styles.body}>Last response: {summary.last_reply}</Text> : null}
    {summary.business ? <Text style={styles.badge}>{businessLabel(summary.business)}</Text> : null}
    {saved === false ? <Text style={styles.error}>Call history could not be saved.</Text> : null}
  </View>;
}

function Transcript({ turns }: { turns: CallTurn[] }) {
  if (!turns.length) return <Text style={styles.body}>Your conversation will appear here as you speak.</Text>;
  return <View style={styles.transcript}>
    {turns.map(turn => <View key={turn.turn_id} style={styles.transcript}>
      <View style={styles.userBubble}>
        <Text style={styles.label}>You{turn.final ? '' : ' · listening'}</Text>
        <Text style={styles.messageText}>{turn.text || (turn.status === 'pending' ? '…' : 'Speech unavailable')}</Text>
      </View>
      {turn.reply ? <View style={styles.agentBubble}>
        <Text style={styles.label}>VoiceResolve</Text>
        <Text style={styles.messageText}>{turn.reply}</Text>
        {turn.business ? <Text style={styles.badge}>{businessLabel(turn.business)}</Text> : null}
      </View> : null}
      {['interrupted', 'failed', 'incomplete'].includes(turn.status) ?
        <Text style={styles.turnStatus}>{turn.status === 'interrupted' ? 'Response interrupted'
          : turn.status === 'failed' ? 'Turn failed' : 'Response incomplete'}</Text> : null}
    </View>)}
  </View>;
}

function Call({ api, navigation, route }: { api: VoiceApi } & NativeStackScreenProps<Routes, 'Call'>) {
  const [state, setState] = useState<CallState>({ phase: 'idle', muted: true, message: '' });
  const [changingMic, setChangingMic] = useState(false);
  const active = useRef<CallController | null>(null);
  const micBusy = useRef(false);
  const scroll = useRef<ScrollView>(null);
  const mode = route.params?.mode ?? 'conversation';

  useEffect(() => {
    const room = new Room();
    const guard = new ReplyAudioGuard();
    let mounted = true;
    const media = roomMedia(room, {
      permission: async () => (await permissions.request({ name: 'microphone' })) === true,
      startAudio: () => AudioSession.startAudioSession(),
      stopAudio: () => AudioSession.stopAudioSession(),
    });
    const controller = new CallController(api, media, next => { if (mounted) setState(next); }, { mode });
    const disconnected = () => { guard.clear(); controller.disconnected(); };
    const reconnecting = () => controller.reconnecting();
    const reconnected = () => { void controller.reconnected(); };
    const subscribed: RoomEventCallbacks['trackSubscribed'] = (track, pub, participant) => {
      if (track instanceof RemoteAudioTrack) guard.subscribed(participant.identity, track, pub);
    };
    const unsubscribed: RoomEventCallbacks['trackUnsubscribed'] = (_track, pub) => guard.unsubscribed(pub.trackSid);
    const data: RoomEventCallbacks['dataReceived'] = (payload, participant, kind, topic) => {
      guard.interrupted(payload, participant?.identity, kind, topic);
    };
    const workerLeft: RoomEventCallbacks['participantDisconnected'] = participant => {
      if (participant.identity === 'worker') { guard.clear(); void controller.refresh(); }
    };
    room.on(RoomEvent.Disconnected, disconnected);
    room.on(RoomEvent.Reconnecting, reconnecting);
    room.on(RoomEvent.SignalReconnecting, reconnecting);
    room.on(RoomEvent.Reconnected, reconnected);
    room.on(RoomEvent.TrackSubscribed, subscribed);
    room.on(RoomEvent.TrackUnsubscribed, unsubscribed);
    room.on(RoomEvent.DataReceived, data);
    room.on(RoomEvent.ParticipantDisconnected, workerLeft);
    const lifecycle = AppState.addEventListener('change', next => {
      if (next === 'background') controller.background();
      if (next === 'active') controller.foreground();
    });
    active.current = controller;
    void controller.start();
    return () => {
      mounted = false;
      lifecycle.remove();
      room.off(RoomEvent.Disconnected, disconnected);
      room.off(RoomEvent.Reconnecting, reconnecting);
      room.off(RoomEvent.SignalReconnecting, reconnecting);
      room.off(RoomEvent.Reconnected, reconnected);
      room.off(RoomEvent.TrackSubscribed, subscribed);
      room.off(RoomEvent.TrackUnsubscribed, unsubscribed);
      room.off(RoomEvent.DataReceived, data);
      room.off(RoomEvent.ParticipantDisconnected, workerLeft);
      guard.clear();
      active.current = null;
      void controller.end();
    };
  }, [api, mode]);

  const finished = state.phase === 'ended' || state.phase === 'error';
  usePreventRemove(!finished, () => {});
  const connected = state.phase === 'connected';
  const waiting = ['connecting', 'idle', 'ending', 'reconnecting'].includes(state.phase);
  const activity = state.snapshot?.activity;
  const heading = connected ? (state.muted ? 'Microphone muted' : activity === 'thinking' ? 'Thinking' : activity === 'speaking' ? 'Speaking' : 'Listening')
    : state.phase === 'reconnecting' ? 'Reconnecting' : state.phase === 'error' ? 'Unable to connect'
    : state.phase === 'ended' ? 'Call ended' : state.phase === 'ending' ? 'Ending call' : 'Connecting';

  async function toggle() {
    if (micBusy.current) return;
    micBusy.current = true;
    setChangingMic(true);
    try { await active.current?.toggleMute(); }
    finally { micBusy.current = false; setChangingMic(false); }
  }

  return <SafeAreaView edges={['bottom']} style={styles.safe}>
    <View style={styles.callPage}>
      <View style={styles.callHeader}>
        <View style={styles.statusRow}>
          <View style={[styles.statusDot, connected && styles.statusConnected]} />
          <Text style={styles.label}>{mode === 'business' ? 'Business support' : 'General conversation'}</Text>
          {waiting ? <ActivityIndicator color={colors.accent} /> : null}
        </View>
        <Text style={styles.callHeading}>{heading}</Text>
        <Text accessibilityLiveRegion="polite" style={styles.body}>
          {state.message || (connected ? 'Call connected' : 'Voice session')}
        </Text>
        {state.syncLost && !finished ? <Text style={styles.error}>Transcript connection interrupted. Retrying…</Text> : null}
      </View>
      <ScrollView ref={scroll} style={styles.transcriptScroll} contentContainerStyle={styles.transcriptContent}
        onContentSizeChange={() => { if (!finished) scroll.current?.scrollToEnd({ animated: true }); }}>
        <Transcript turns={state.snapshot?.turns ?? []} />
        {finished && state.snapshot ? <Summary summary={state.snapshot.summary} saved={state.snapshot.history_saved} /> : null}
      </ScrollView>
      <View style={styles.callControls}>
        {connected || state.phase === 'reconnecting' ? <Button title={state.muted ? 'Unmute microphone' : 'Mute microphone'}
          secondary disabled={changingMic || !connected} onPress={() => void toggle()} /> : null}
        {finished ? <Button title="Back to voice support" onPress={() => navigation.goBack()} /> :
          <Button title={state.phase === 'ending' ? 'Ending call…' : 'End call'} danger
            disabled={state.phase === 'ending'} onPress={() => void active.current?.end()} />}
      </View>
    </View>
  </SafeAreaView>;
}

function History({ api, navigation }: { api: VoiceApi } & NativeStackScreenProps<Routes, 'History'>) {
  const [items, setItems] = useState<CallHistoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [more, setMore] = useState(false);
  const [error, setError] = useState('');
  const mounted = useRef(true);
  const busy = useRef(false);
  async function load(offset = 0) {
    if (busy.current) return;
    busy.current = true;
    setLoading(true); setError('');
    try {
      const page = await api.history(offset);
      if (mounted.current) { setItems(previous => offset ? [...previous, ...page] : page); setMore(page.length === 50); }
    } catch (err) { if (mounted.current) setError(err instanceof Error ? err.message : 'Call history unavailable.'); }
    finally { busy.current = false; if (mounted.current) setLoading(false); }
  }
  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false; }; }, [api]);
  return <SafeAreaView edges={['bottom']} style={styles.safe}>
    <FlatList data={items} keyExtractor={item => item.session_id} contentContainerStyle={styles.page}
      refreshing={loading && !!items.length} onRefresh={() => void load()}
      ListEmptyComponent={loading ? <ActivityIndicator color={colors.accent} /> :
        <Text style={styles.body}>{error || 'Completed calls will appear here.'}</Text>}
      renderItem={({ item }) => <Pressable accessibilityRole="button" style={styles.card}
        onPress={() => navigation.navigate('CallDetail', { sessionId: item.session_id })}>
        <View style={styles.statusRow}><Text style={styles.label}>{item.mode === 'business' ? 'Business support' : 'General conversation'}</Text>
          <Text style={styles.meta}>{new Date(item.started_at).toLocaleString()}</Text></View>
        <Text style={styles.value}>{outcomeLabels[item.summary.outcome]}</Text>
        <Text style={styles.body} numberOfLines={2}>{item.summary.last_request || item.reason || 'Call ended'}</Text>
        <Text style={styles.badge}>{item.summary.completed_turns} answered · {item.summary.interrupted_turns} interrupted</Text>
      </Pressable>}
      ListFooterComponent={<View style={styles.transcript}>
        {error && items.length ? <Text style={styles.error}>{error}</Text> : null}
        {error ? <Button title="Retry" secondary onPress={() => void load()} /> : null}
        {more ? <Button title="Load more" secondary disabled={loading} onPress={() => void load(items.length)} /> : null}
      </View>} />
  </SafeAreaView>;
}

function CallDetail({ api, route }: { api: VoiceApi } & NativeStackScreenProps<Routes, 'CallDetail'>) {
  const [data, setData] = useState<CallSnapshot>();
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    api.status(route.params.sessionId, controller.signal).then(value => {
      if (!controller.signal.aborted) setData(value);
    }).catch(err => { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Call details unavailable.'); });
    return () => controller.abort();
  }, [api, route.params.sessionId]);
  return <SafeAreaView edges={['bottom']} style={styles.safe}>
    {data ? <ScrollView contentContainerStyle={styles.page}>
      <Text style={styles.label}>{data.mode === 'business' ? 'Business support' : 'General conversation'}</Text>
      <Text style={styles.meta}>{new Date(data.started_at).toLocaleString()}</Text>
      <Summary summary={data.summary} saved={data.history_saved} />
      <Text style={styles.value}>Conversation</Text>
      <Transcript turns={data.turns} />
    </ScrollView> : <View style={styles.page}>{error ? <Text style={styles.error}>{error}</Text> : <ActivityIndicator color={colors.accent} />}</View>}
  </SafeAreaView>;
}

export default function App() {
  const [auth, setAuth] = useState<Auth | null>(null);
  return <NavigationContainer>
    <StatusBar barStyle="dark-content" backgroundColor={colors.background} />
    <Stack.Navigator screenOptions={{ headerStyle: { backgroundColor: colors.background },
      headerTintColor: colors.ink, headerShadowVisible: false, contentStyle: { backgroundColor: colors.background } }}>
      {auth ? <Stack.Group navigationKey="signed-in">
        <Stack.Screen name="Home" options={{ title: 'VoiceResolve' }}>
          {props => <Home {...props} auth={auth} onSignOut={() => setAuth(null)} />}
        </Stack.Screen>
        <Stack.Screen name="Call" options={{ title: 'Voice call', headerBackVisible: false, gestureEnabled: false }}>
          {props => <Call {...props} api={auth.api} />}
        </Stack.Screen>
        <Stack.Screen name="History" options={{ title: 'Call history' }}>
          {props => <History {...props} api={auth.api} />}
        </Stack.Screen>
        <Stack.Screen name="CallDetail" options={{ title: 'Call details' }}>
          {props => <CallDetail {...props} api={auth.api} />}
        </Stack.Screen>
      </Stack.Group> : <Stack.Screen name="SignIn" options={{ headerShown: false }}>
        {() => <SignIn onSignedIn={setAuth} />}
      </Stack.Screen>}
    </Stack.Navigator>
  </NavigationContainer>;
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  page: { flexGrow: 1, paddingHorizontal: 24, paddingVertical: 24, gap: 16 },
  brand: { color: colors.accent, fontSize: 24, fontWeight: '800', letterSpacing: -0.5, marginBottom: 24 },
  eyebrow: { color: colors.accent, fontSize: 12, fontWeight: '700', letterSpacing: 1.4 },
  heading: { fontSize: 34, lineHeight: 41, fontWeight: '700', color: colors.ink, letterSpacing: -1.2 },
  body: { fontSize: 16, lineHeight: 24, color: colors.secondary },
  card: { borderColor: colors.border, borderWidth: 1, borderRadius: 18, padding: 20, gap: 12, backgroundColor: colors.white },
  label: { color: colors.ink, fontSize: 13, fontWeight: '600' },
  value: { color: colors.ink, fontSize: 18, fontWeight: '600' },
  input: { color: colors.ink, backgroundColor: colors.background, fontSize: 16, borderWidth: 1,
    borderColor: colors.border, borderRadius: 10, minHeight: 52, paddingHorizontal: 12 },
  button: { backgroundColor: colors.accent, borderRadius: 12, minHeight: 54,
    alignItems: 'center', justifyContent: 'center', paddingHorizontal: 18, paddingVertical: 14 },
  buttonText: { color: colors.white, fontSize: 16, fontWeight: '700', textAlign: 'center' },
  secondaryButton: { borderWidth: 1, borderColor: colors.border, backgroundColor: colors.white },
  secondaryText: { color: colors.ink },
  dangerButton: { backgroundColor: colors.error },
  dimmed: { opacity: 0.6 },
  error: { color: colors.error, fontSize: 14, lineHeight: 21 },
  callPage: { flex: 1, gap: 12 },
  callHeader: { paddingHorizontal: 24, paddingBottom: 12, gap: 6, borderBottomWidth: 1, borderColor: colors.border },
  callHeading: { fontSize: 28, fontWeight: '700', color: colors.ink },
  statusRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
  statusDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: colors.border },
  statusConnected: { backgroundColor: colors.accent },
  transcriptScroll: { flex: 1 },
  transcriptContent: { paddingHorizontal: 20, paddingVertical: 8, gap: 16 },
  transcript: { gap: 10 },
  userBubble: { backgroundColor: colors.light, borderRadius: 14, padding: 14, marginLeft: 32, gap: 5 },
  agentBubble: { backgroundColor: colors.white, borderWidth: 1, borderColor: colors.border, borderRadius: 14, padding: 14, marginRight: 24, gap: 5 },
  messageText: { color: colors.ink, fontSize: 16, lineHeight: 23 },
  badge: { color: colors.accent, fontWeight: '600', fontSize: 13 },
  meta: { color: colors.secondary, fontSize: 12 },
  turnStatus: { color: colors.secondary, fontSize: 13, textAlign: 'center' },
  summary: { padding: 16, gap: 10, backgroundColor: colors.light, borderRadius: 16 },
  callControls: { paddingHorizontal: 24, paddingBottom: 16, paddingTop: 12, gap: 10, borderTopWidth: 1, borderColor: colors.border },
});
