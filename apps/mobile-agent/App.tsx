import React, { useCallback, useEffect, useState } from 'react';
import { Alert, AppState, BackHandler, Keyboard, Image, Pressable, ScrollView, StatusBar, StyleSheet, Text, TextInput, View } from 'react-native';
import { expo } from './app.json';
import Ionicons from '@expo/vector-icons/Ionicons';
import { SafeAreaView } from 'react-native-safe-area-context';
import { router, useLocalSearchParams } from 'expo-router';
import { gmailReview, needsAttention, recoveryStep, type ExecutionHold, type LocalResult } from './lib/execution-hold';
import {
  ACTIONS, CHANNELS, GMAIL_UNSUPPORTED, GMAIL_UNSUPPORTED_REASON, PHONE_PROTOCOL, channelLabel, channelRows, gmailDeviceState, gmailHistorySender, isGmailAppSend, isLegacyGmailDraft, isSocialChannel, senderMatches, socialAccounts,
  type GmailIdentity, type SenderSnapshot,
} from './lib/channels';
import PermissionGuide, { accessibilityLabel } from './PermissionGuide';
import ReplyNotifications from './ReplyNotifications';
import PairingScanner from './PairingScanner';
import { PairingTicket, pairingServer, parsePairingTicket } from './lib/pairing';
import Executor, { PhoneStatus } from './modules/beacon-executor';

type Job = { id: string; attempt: number; lease: string; snapshot: SenderSnapshot & { target: string; body: string; lead_name: string; subject?: string } };
type JournalEntry = LocalResult & { navigation_history?: string[]; detail?: string; updated_at?: number; snapshot: Job['snapshot']; verified_sender?: string };
const gmailInstruction = '网页确认后，手机会使用 Gmail 当前登录账号自动发送邮件。切换账号请在 Gmail 中操作。';
const gmailUnsupportedHint = `${GMAIL_UNSUPPORTED}。${GMAIL_UNSUPPORTED_REASON}`;
const gmailReviewHint = '请核对 Gmail 的已发送、发件箱和草稿，再到网页「我的手机」记录结果。请勿重复发送。';
const RED = '#cf010e';
async function request(url: string, options: RequestInit) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : Array.isArray(data.detail) ? data.detail.map((d: { msg: string }) => d.msg).join('；') : `请求失败 ${response.status}`);
    return data;
  } catch (e) {
    if (e instanceof Error && (e.name === 'AbortError' || e instanceof TypeError || /fetch.*cancel|network request failed/i.test(e.message))) {
      throw new Error('连接不到 Beacon。局域网请检查手机和电脑是否在同一网络、电脑 IP 和端口是否正确；云端请检查网络。配对仍保留，可重新连接。');
    }
    throw e;
  } finally { clearTimeout(timer); }
}
const outcomeLabels: Record<string, string> = { sent: '已发送', failed: '未发送', unknown: '结果待核对', claimed: '待确认执行', preparing: '正在核对消息', preflight: '正在检查发送条件', click_attempted: '正在核对发送结果', needs_action: '需要手机处理', request_submitted: '请求已提交', unavailable: '已完成 · 不可联系' };
export default function App() {
  const params = useLocalSearchParams<{ tab?: string; panel?: string; from?: string }>();
  const tab = ['任务', '记录', '设备'].includes(params.tab || '') ? params.tab! : '任务';
  const panel = params.panel || '';
  const setTab = (value: string) => { Keyboard.dismiss(); router.setParams({ tab: value, panel: '', from: '' }); setNotice(''); };
  const setPanel = (value: string) => { Keyboard.dismiss(); router.setParams({ panel: value, from: '' }); setNotice(''); };
  const fromTasks = panel === 'permissions' && (params.from === 'tasks' || params.from === 'help');
  function openPermissions(showHelp = false) {
    Keyboard.dismiss();
    setNotice('');
    router.setParams({ tab: '设备', panel: 'permissions', from: showHelp ? 'help' : 'tasks' });
  }
  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (panel) { router.setParams({ tab: fromTasks ? '任务' : tab, panel: '', from: '' }); return true; }
      if (tab !== '任务') { router.setParams({ tab: '任务', panel: '' }); return true; }
      return false;
    });
    return () => sub.remove();
  }, [fromTasks, panel, tab]);
  const [recordFilter, setRecordFilter] = useState('全部');
  const [expandedRecord, setExpandedRecord] = useState<string>();
  const [ticket, setTicket] = useState<PairingTicket>();
  const [manual, setManual] = useState(false);
  const [server, setServer] = useState('https://beacon.ai-onestep.com');
  const [code, setCode] = useState('');
  const [label, setLabel] = useState(() => Executor.status().deviceName || 'Android 手机');
  const [savedLabel, setSavedLabel] = useState(() => Executor.status().deviceName || 'Android 手机');
  const [{ identity: gmail, autoSend: gmailAutoSend }, setGmailState] = useState(() => gmailDeviceState());
  const [account, setAccount] = useState('');
  const [accounts, setAccounts] = useState<Record<string, string>>({});
  const [replyJob, setReplyJob] = useState<string>();
  const [reply, setReply] = useState('');
  const [accountCandidate, setAccountCandidate] = useState<{channel: string; identity: string; observed_at: number; source?: string; model?: string}>();
  const [selectedChannel, setSelectedChannel] = useState('whatsapp');
  const [paired, setPaired] = useState(false);
  const [connectionPaused, setConnectionPaused] = useState(() => Executor.connectionPaused());
  const [switching, setSwitching] = useState(false);
  const [ready, setReady] = useState(false);
  const [initialized, setInitialized] = useState(false), [connected, setConnected] = useState(false);
  const [status, setStatus] = useState<PhoneStatus>();
  const [job, setJob] = useState<Job>();
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');
  const [connectionError, setConnectionError] = useState('');
  const [connectedAt, setConnectedAt] = useState<string>();
  const [pending, setPending] = useState(0);
  const [hold, setHold] = useState<ExecutionHold | null>();
  const [reviews, setReviews] = useState<ExecutionHold[]>();
  const [replyPermission, setReplyPermission] = useState(false);
  const [checksExpanded, setChecksExpanded] = useState(false);
  const [hasWorked, setHasWorked] = useState(false);
  function inspect() {
    try {
      const s = Executor.status(); setStatus(s); setReady(s.autoEnabled);
      setReplyPermission(Executor.notificationStatus().granted);
      if (s.autoEnabled) setHasWorked(true);
      const paused = Executor.connectionPaused(); setConnectionPaused(paused);
      setConnected(!paused && s.platformConnected); setConnectionError(s.connectionError);
      if (s.connectionLastContact) setConnectedAt(new Date(s.connectionLastContact).toLocaleTimeString());
      const j = s.journal ? JSON.parse(s.journal) : undefined;
      setJob(j?.phase === 'claimed' && !j.reported && !j.outcome ? j : undefined);
    } catch (e) { setNotice(String(e)); }
  }
  useEffect(() => {
    let disposed = false;
    void Promise.resolve().then(() => {
    if (disposed) return;
    try { const c = Executor.credentials(); if (c.token) {
      setPaired(true); setServer(c.server);
      if (Executor.connectionPaused()) setInitialized(true);
      else void request(c.server + '/api/mobile/device/state', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + c.token }, body: '{}' }).then(profile => {
        const current = Executor.credentials();
        if (disposed || current.server !== c.server || current.token !== c.token) return;
        if (profile.label && profile.label !== '我的手机') { setLabel(profile.label); setSavedLabel(profile.label); }
        setGmailState(gmailDeviceState(profile));
        if (profile.accounts) setAccounts(socialAccounts(profile.accounts));
        if (profile.account) { setAccount(current => current || profile.account); }
        setHold(profile.hold); setReviews(profile.reviews); setPending(profile.pending_count || 0);
      }).catch(e => setConnectionError(e instanceof Error ? e.message : String(e))).finally(() => setInitialized(true));
    } else setInitialized(true); } catch (e) { setInitialized(true); setNotice('设备凭据读取失败，请重新配对：' + String(e)); }
    try { const s = Executor.status(); if (s.savedAccounts && Object.keys(JSON.parse(s.savedAccounts)).length) setAccounts(socialAccounts(JSON.parse(s.savedAccounts))); if (s.savedAccount) { setAccount(s.savedAccount); } } catch { /* Runtime checks show the native error separately. */ }
    inspect();
    });
    const timer = setInterval(inspect, 2000); const sub = AppState.addEventListener('change', s => { if (s === 'active') inspect(); });
    return () => { disposed = true; clearInterval(timer); sub.remove(); };
  }, []);
  const call = useCallback(async (path: string, body: object) => {
    if (Executor.connectionPaused() && !['/disconnect', '/unbind'].includes(path)) throw new Error('当前已断开，请先重新连接平台');
    const c = Executor.credentials();
    return request(c.server + '/api/mobile/device' + path, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + c.token }, body: JSON.stringify(body) });
  }, []);
  const checkQueue = useCallback(async () => {
    const { token, server: address } = Executor.credentials();
    const profile = await call('/state', {});
    const current = Executor.credentials();
    if (Executor.connectionPaused() || current.token !== token || current.server !== address) return;
    setGmailState(gmailDeviceState(profile));
    setPending(profile.pending_count || 0);
    setHold(profile.hold); setReviews(profile.reviews);
    return profile;
  }, [call]);
  const canRefresh = initialized && paired && connected && !connectionPaused && !status?.running;
  const idle = canRefresh && !status?.autoEnabled;
  const gmailReviewId = gmailReview(reviews)?.id;
  useEffect(() => {
    if (!canRefresh) return;
    const refresh = () => { void checkQueue().catch(() => { /* Keep the last known blocker until a successful check. */ }); };
    refresh();
    const sub = AppState.addEventListener('change', state => { if (state === 'active') refresh(); });
    const timer = (idle && hold?.id) || gmailReviewId ? setInterval(() => {
      if (AppState.currentState === 'active') refresh();
    }, 5000) : undefined;
    return () => { sub.remove(); if (timer) clearInterval(timer); };
  }, [canRefresh, idle, hold?.id, gmailReviewId, checkQueue, status?.autoError, status?.journal]);
  async function action(key: string, fn: () => Promise<void>) { if (busy) return; Keyboard.dismiss(); setBusy(key); setNotice(''); try { await fn(); inspect(); } catch (e) { const message = e instanceof Error ? e.message : String(e); setNotice(message.replace(/^[\s\S]*Caused by:\s*(?:java\.lang\.[A-Za-z]+Exception:\s*)?/, '')); if (key === 'pair') Alert.alert('未能配对', message); } finally { setBusy(''); } }
  const heartbeat = useCallback(async (active: boolean, phoneLabel = savedLabel) => {
    const device = Executor.status();
    const before = Executor.credentials();
    const response = await call('/heartbeat', {
      label: phoneLabel.trim() || device.deviceName, account,
      accounts: socialAccounts({ ...accounts, whatsapp: account }),
      installed: device.installed, ready: active, accessibility: device.accessibility, unlocked: device.unlocked,
      app_version: expo.version, protocol: PHONE_PROTOCOL,
    });
    const current = Executor.credentials();
    if (Executor.connectionPaused() || before.token !== current.token || before.server !== current.server) return response;
    setConnected(true); setConnectionError(''); setConnectedAt(new Date().toLocaleTimeString());
    setGmailState(gmailDeviceState(response));
    setPending(response.pending_count || 0);
    if (active && response.status !== 'ready') setReady(false);
    return response;
  }, [savedLabel, account, accounts, call]);
  useEffect(() => {
    if (!paired || !initialized || connectionPaused) return;
    let disposed = false;
    void Promise.resolve().then(() => {
      if (disposed) return;
      try { Executor.startConnection(); } catch (e) { setConnectionError(String(e)); }
    });
    return () => { disposed = true; };
  }, [paired, initialized, connectionPaused]);
  async function pairDevice(address: string, pairingCode: string) {
    if (Executor.status().running || job || (status?.journal && !JSON.parse(status.journal).reported)) throw new Error('请先处理当前任务或回填记录，再更换设备配对');
    const base = pairingServer(address);
    if (!/^\d{6}$/.test(pairingCode.trim())) throw new Error('请输入 6 位数字配对码');
    if (!label.trim()) throw new Error('请填写手机名称');
    const data = await request(base + '/api/mobile/device/pair', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: pairingCode.trim(), label: label.trim() }) });
    if (paired) { try { await call('/unbind', {}); } catch { /* Old server may be unreachable; the phone stops using its credentials. */ } }
    Executor.configure(base, data.token); setGmailState(gmailDeviceState()); setAccount(''); setAccounts({}); setJob(undefined); Executor.startConnection(); setConnectionPaused(false); setSwitching(false); setSavedLabel(label.trim()); setServer(base); setCode(''); setPaired(true); setInitialized(true); setConnected(false); setReady(false); setPending(0); setHold(undefined); setReviews(undefined); setConnectedAt(undefined); setTab('任务'); setNotice(`已绑定到 ${data.owner || '当前网页账号'}，请核对本方账号并连接检查。`);
  }
  async function updateAddress() {
    if (Executor.status().running || job) throw new Error('请先处理当前任务');
    const base = pairingServer(server); const current = Executor.credentials();
    const profile = await request(base + '/api/mobile/device/state', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + current.token }, body: '{}' });
    if (!['paired', 'ready'].includes(profile.status)) throw new Error('新地址未确认此设备，请重新配对');
    Executor.updateAddress(base, current.server); setServer(base); setConnectionPaused(false); setReady(false); setConnectionError('');
    setGmailState(gmailDeviceState(profile));
    setHold(profile.hold); setReviews(profile.reviews); setPending(profile.pending_count || 0); setNotice('平台地址已更新，配对及账号记录已保留；执行已暂停。');
  }
  async function reconnect() {
    Executor.setConnectionPaused(false); Executor.startConnection(); setConnectionPaused(false);
    try { const active = Executor.status().autoEnabled; await heartbeat(active); setNotice(active ? '平台已连接，自动执行保持开启。' : '平台已连接；点击运行检查后再开启执行。'); }
    catch (e) { setConnected(false); setConnectionError(e instanceof Error ? e.message : String(e)); throw e; }
  }
  async function disconnect() {
    if (Executor.status().running) throw new Error('正在执行任务，请完成后再断开');
    Executor.pause(); Executor.setConnectionPaused(true); setConnectionPaused(true); setReady(false); setConnected(false);
    try { await call('/disconnect', {}); } catch { /* Keep the local disconnect even when offline. */ }
    setNotice('已断开，配对和账号记录已保留。');
  }
  async function unbind() {
    if (Executor.status().running || job || (status?.journal && !JSON.parse(status.journal).reported)) throw new Error('请先处理当前任务及未回填记录');
    await call('/unbind', {});
    Executor.clearConnection(); setGmailState(gmailDeviceState()); setAccount(''); setAccounts({}); setPaired(false); setReady(false); setConnected(false); setConnectionPaused(true); setPending(0); setHold(undefined); setReviews(undefined); setConnectedAt(undefined); setConnectionError('');
    setNotice('已解除绑定，可以扫描另一平台的配对码。');
  }
  function clearGmailIdentity(identity: GmailIdentity) {
    Alert.alert('清除旧版发件账号记录？',
      `将清除 ${identity.address} 的记录，并取消使用该记录的旧版待发任务。此操作不会切换或退出 Gmail 账号。`,
      [
        { text: '取消', style: 'cancel' },
        { text: '清除', style: 'destructive', onPress: () => void action('clear-gmail', async () => {
          await call('/gmail', { address: null, expected_revision: identity.revision });
          setGmailState(previous => ({ ...previous, identity: undefined }));
          setNotice(gmailAutoSend ? '旧记录已清除。手机仍使用 Gmail 当前登录账号。' : '旧记录已清除。');
          await checkQueue().catch(() => { /* Status refresh will retry when the app returns to the foreground. */ });
        }) },
      ]);
  }
  async function start() {
    if (connectionPaused || !connected) await reconnect();
    const s = Executor.status();
    if (!s.accessibility) { openPermissions(); return; }
    if (account && !/^\+[1-9]\d{6,14}$/.test(account)) throw new Error('请核对 WhatsApp 的完整国际号码');
    if (!s.unlocked) throw new Error('请先解锁手机屏幕');
    if (!s.installed?.length) throw new Error('请先安装要使用的渠道 App');
    const profile = await heartbeat(true);
    setHold(profile.hold); setReviews(profile.reviews);
    if (recoveryStep(false, profile.hold) === 'wait') {
      await heartbeat(false);
      return;
    }
    if (profile.status !== 'ready') throw new Error('平台已连接，但运行检查未通过，请检查无障碍服务。');
    if (account) Executor.rememberAccount(account); Executor.rememberAccounts(JSON.stringify(socialAccounts({ ...accounts, whatsapp: account }))); Executor.startAutomatic(); setReady(true); setNotice('');
  }
  const button = (title: string, key: string, fn: () => Promise<void> | void, secondary = false) => <Pressable disabled={!!busy} style={[styles.button, secondary && styles.secondary, !!busy && { opacity: .6 }]} onPress={() => void action(key, async () => { await fn(); })}><Text style={[styles.buttonText, secondary && { color: RED }]}>{busy === key ? '处理中…' : title}</Text></Pressable>;
  const field = (placeholder: string, value: string, onChange: (v: string) => void, secure = false) => <TextInput style={styles.input} placeholder={placeholder} value={value} onChangeText={onChange} secureTextEntry={secure} autoCapitalize="none" autoCorrect={false} />;
  const executionReady = ready && connected && !!status?.accessibility && !!status?.unlocked;
  const needsAccess = paired && connected && !status?.autoEnabled && !status?.accessibility;
  const checksPassed = paired && connected && status?.accessibility && status.unlocked && status.installed.length > 0;
  const workState = status?.running ? '正在执行' : status?.autoEnabled && !status.unlocked ? '等待解锁' : executionReady ? status?.autoEnabled ? '自动执行中' : '已就绪' : checksPassed ? '可开始工作' : '待运行检查';
  const platformLabel = !paired ? '未绑定' : connectionPaused ? '已断开' : connected ? '已连接' : connectionError ? '连接中断' : '连接中';
  const row = (title: string, detail: string, onPress: () => void) => <Pressable accessibilityRole="button" onPress={onPress} style={styles.settingRow}><Text style={styles.rowTitle}>{title}</Text><Text style={styles.rowDetail}>{detail}</Text></Pressable>;
  const entries: { raw: string; j: JournalEntry }[] = (status?.history || []).flatMap(raw => { try { return [{ raw, j: JSON.parse(raw) }]; } catch { return []; } });
  const completed = entries.filter(({j}) => ['sent', 'request_submitted', 'unavailable'].includes(j.outcome || '')).length;
  const unfinished = entries.find(({j}) => !j.reported)?.j;
  const autoError = status?.autoError || '';
  const legacyHold = hold === undefined && autoError.includes('存在未结算执行');
  const recovery = idle ? recoveryStep(!!unfinished, hold) : null;
  const interrupted = unfinished || entries.find(({j}) => j.id === hold?.id)?.j;
  const reviewCount = reviews?.length ?? entries.filter(({j}) => j.outcome === 'unknown' && j.reported).length;
  const reviewRecord = entries.find(({j}) => gmailReviewId ? j.id === gmailReviewId
    : j.reported && j.outcome === 'unknown' && needsAttention(j, reviews))?.j;
  const needsAction = entries.filter(({j}) => needsAttention(j, reviews)).length;
  const records = entries.filter(({j}) => recordFilter === '全部' || (recordFilter === '已完成'
    ? j.reported && ['sent', 'request_submitted', 'unavailable'].includes(j.outcome || '')
    : needsAttention(j, reviews)));
  const stateLabel = recovery === 'report' ? '等待回填' : recovery ? '已暂停，查看任务页' : workState;
  const hasGmail = status?.installed?.includes('gmail');
  const workHint = executionReady ? '等待网页已确认的任务，收到后自动执行'
    : '开始后持续接收网页已确认的任务';
  const recordLabel = (j: JournalEntry) => {
    if (j.outcome === 'unknown' && !needsAttention(j, reviews)) return '结果见网页';
    if (isLegacyGmailDraft(j.snapshot)) {
      if (j.outcome === 'unknown' && j.reason_code === 'gmail_draft_opened') return '邮件待核对';
      if (!j.outcome && j.phase === 'preflight') return '准备打开 Gmail';
      if (!j.outcome && j.phase === 'gmail_handoff') return '正在打开 Gmail';
    }
    return outcomeLabels[j.outcome || j.phase] || '处理中';
  };
  const recordDetail = (j: JournalEntry) => {
    if (j.snapshot?.channel === 'gmail' && j.outcome === 'unknown') {
      if (!needsAttention(j, reviews)) return '请到网页查看这封邮件的实际结果';
      // 旧版回执含当时的暂停和手动发送说明。保留原始日志，页面只提示核对。
      if (isLegacyGmailDraft(j.snapshot)) return '旧版预填邮件，请在 Gmail 核对记录，勿重发。';
    }
    return j.detail;
  };
  const legacyHint = '当前服务器仍要求先核对，请在网页「客户沟通」筛选「结果待核对」，核实实际收发情况后记录结果。升级服务器后可继续处理其他消息。';
  const platformBadge = (platform: string) => platform === 'gmail'
    ? <View style={[styles.platformIcon, { backgroundColor: '#fff0ee' }]}><Ionicons name="mail-outline" size={22} color="#bb4338" /></View>
    : <View style={[styles.platformIcon, { backgroundColor: platform === 'whatsapp' ? '#edf6ef' : platform === 'instagram' ? '#fbf0f3' : '#eef3fa' }]}><Text style={[styles.platformLetter, { color: platform === 'whatsapp' ? '#3d8651' : platform === 'instagram' ? '#b35b7a' : '#3568a8' }]}>{({whatsapp:'W',facebook:'f',instagram:'◎',linkedin:'in',tiktok:'♪',youtube:'▶',x:'X'} as Record<string,string>)[platform] || '•'}</Text></View>;
  const panelTitles: Record<string,string> = { connection: '连接与配对', accounts: '渠道账号', permissions: '运行权限', notifications: '客户回复通知', about: '关于手机助手' };
  return <SafeAreaView style={styles.root} edges={['top', 'bottom']}><StatusBar barStyle="dark-content" />
    <View style={styles.topBar}>
      <View style={styles.brandRow}>{tab === '任务' && <Image source={require('./assets/brand/logo.png')} style={styles.logo} resizeMode="contain" accessibilityLabel="小当家" />}<Text style={styles.title}>{tab === '任务' ? '手机助手' : tab === '记录' ? '执行记录' : '设备与连接'}</Text></View>
      <Pressable accessibilityRole="button" accessibilityLabel={`平台${platformLabel}，查看连接详情`} hitSlop={8} onPress={() => { setTab('设备'); router.setParams({ tab: '设备', panel: 'connection' }); }} style={styles.statusChip}><View style={[styles.statusDot, { backgroundColor: connected ? '#429460' : '#b48a43' }]} /><Text style={[styles.statusText, { color: connected ? '#38724d' : '#8c6c32' }]}>{platformLabel}</Text></Pressable>
    </View>
    <ScrollView key={`${tab}:${panel}`} style={{ flex: 1, backgroundColor: '#f6f5f2' }} contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
      {!!autoError && (!recovery || recovery === 'report') && <Text accessibilityRole="alert" style={styles.notice}>
        {legacyHold ? legacyHint : autoError}
      </Text>}
      {!!notice && notice !== status?.autoError && <Text accessibilityRole="alert" style={styles.notice}>{notice}</Text>}
      {tab === '任务' && <>
        {recovery ? <View style={styles.card}>
          <Text accessibilityRole="alert" style={styles.heading}>
            {recovery === 'report' ? '上次执行尚未回填' : '上一条任务尚未结束'}
          </Text>
          {interrupted?.snapshot && <Text style={styles.deviceName}>{interrupted.snapshot.lead_name} · {channelLabel(interrupted.snapshot.channel)}</Text>}
          <Text style={styles.small}>{recovery === 'report'
            ? '请先上传本机保存的结果。恢复只回填记录，不会重新执行发送。'
            : '手机一次只操作一条消息。请等待本次执行结束，或到网页「我的手机」查看进度。'}</Text>
          {recovery !== 'report' && !!hold?.wait_seconds && <Text style={styles.caption}>若本次执行未返回结果，约 {hold.wait_seconds} 秒后可继续。状态会自动刷新。</Text>}
          {interrupted && button('查看这条记录', 'record', () => {
            setExpandedRecord(interrupted.id); setRecordFilter('需处理'); setTab('记录');
          }, true)}
          {recovery === 'report'
            ? button('恢复并回填中断记录', 'recover', () => {
                if (!status?.accessibility) { openPermissions(); return; }
                Executor.recover();
              })
            : button('刷新执行状态', 'check-result', async () => {
                const result = await checkQueue();
                if (result?.hold === null) setNotice('手机已空闲，可以继续工作。');
              })}
        </View> : <View style={styles.workCard}>
          <Text style={styles.sectionLabel}>{savedLabel}</Text>
          <Pressable accessibilityRole="button" accessibilityLabel={status?.running ? '正在执行，暂停领取新任务' : executionReady ? '工作中，点击暂停' : !paired ? '绑定手机' : !connected ? '重新连接' : needsAccess ? '检查权限' : '开始工作'} accessibilityState={{disabled: !!busy, busy: busy === 'work'}} disabled={!!busy} style={[styles.workCircle, executionReady && styles.workGreen, hasWorked && !status?.autoEnabled && connected && styles.workPaused, !!busy && {opacity:.65}]} onPress={() => void action('work', async () => {
            if (!paired) { setTab('设备'); router.setParams({tab:'设备',panel:'connection'}); return; }
            if (!connected) { await reconnect(); return; }
            if (Executor.status().autoEnabled) {
              Executor.pauseReceiving(); setReady(false);
              setNotice(status?.running ? '已暂停领取新任务，当前任务继续处理并回填结果。' : '已暂停，点击圆形按钮继续工作。');
              if (connected && !status?.running) await heartbeat(false);
              return;
            }
            if (needsAccess) { openPermissions(); return; }
            await start();
          })}>
            <Ionicons name={busy === 'work' ? 'hourglass-outline' : status?.autoEnabled ? 'pause' : !paired ? 'qr-code-outline' : !connected ? 'refresh' : needsAccess ? 'accessibility-outline' : 'play'} size={38} color="#fff" />
            <Text style={styles.workTitle}>{busy === 'work' ? '检查中' : status?.running ? '正在执行' : executionReady ? '工作中' : !paired ? '绑定手机' : status?.autoEnabled ? (!connected ? '等待连接' : !status?.unlocked ? '等待解锁' : '等待就绪') : !connected ? '重新连接' : needsAccess ? '检查权限' : hasWorked ? '继续工作' : '开始工作'}</Text>
            <Text style={styles.workSubtitle}>{status?.autoEnabled ? '点击暂停领取' : !paired ? '扫码或输入配对码' : !connected ? '恢复连接后开始工作' : needsAccess ? accessibilityLabel(status) : '连接 · 检查 · 接收任务'}</Text>
          </Pressable>
          <Text style={styles.workHint}>{status?.running ? '正在处理当前任务，请保持屏幕解锁' : status?.autoEnabled && !executionReady ? (!connected ? '工作模式保持开启，网络恢复后自动接收任务' : !status?.unlocked ? '工作模式保持开启，解锁后自动继续' : '工作模式保持开启，请处理下方运行检查') : needsAccess ? '查看无障碍服务状态和受限设置说明' : workHint}</Text>
        </View>}
        {reviewCount > 0 && !legacyHold && <View style={styles.card}>
          <View style={styles.sectionRow}>
            <Text style={styles.heading}>{reviewCount} 条消息待核对</Text>
            <Pressable accessibilityRole="button" onPress={() => void action('refresh-reviews', async () => { await checkQueue(); })}>
              <Text style={styles.link}>刷新</Text>
            </Pressable>
          </View>
          {gmailReviewId ? <>
            <Text style={styles.accountLabel}>Gmail · {reviewRecord?.snapshot?.lead_name || '邮件待核对'}</Text>
            <Text style={styles.small}>{gmailReviewHint}</Text>
          </> : <Text style={styles.small}>{reviews === undefined ? '请到网页「客户沟通」查看实际状态。' : '请核实实际收发情况，再到网页「我的手机」记录结果。'}请勿重发原消息。</Text>}
          {reviewRecord && button('查看待核对记录', 'review-record', () => {
            setExpandedRecord(reviewRecord.id); setRecordFilter('需处理'); setTab('记录');
          }, true)}
        </View>}
        <View style={styles.card}>
          <Pressable accessibilityRole="button" accessibilityState={{expanded: checksExpanded || !checksPassed}} onPress={() => setChecksExpanded(v => !v)} style={styles.sectionRow}>
            <Text style={styles.heading}>就绪检查</Text><Text style={styles.link}>{checksPassed ? (checksExpanded ? '收起检查' : '检查通过 · 展开') : '请完成下方检查'}</Text>
          </Pressable>
          {(checksExpanded || !checksPassed) && <>
            {row('平台连接', platformLabel + (connected ? ' · 查看' : ' · 去连接'), () => { if (paired && !connected) void action('check-connect', reconnect); else { setTab('设备'); router.setParams({tab:'设备',panel:'connection'}); } })}
            {row('无障碍服务 · 必需', accessibilityLabel(status) + ' · 查看', () => openPermissions())}
            {status && !status.accessibility && <Pressable accessibilityRole="button" onPress={() => openPermissions(!status.accessibilityEnabled)} style={styles.back}>
              <Text style={styles.link}>{status.accessibilityEnabled ? '已开启，正在等待系统连接' : '开关是灰色或显示受限？查看处理方法'}</Text>
            </Pressable>}
            {row('客户回复通知 · 可选', replyPermission ? '已授权 · 渠道设置' : '未开启 · 去开启', () => { setTab('设备'); router.setParams({tab:'设备',panel:'notifications'}); })}
            {row('后台运行 · 建议', status?.batteryUnrestricted ? '省电无限制 · 查看' : '去设置', () => Executor.backgroundSettings())}
            <Text style={styles.caption}>{status?.unlocked ? '屏幕已解锁' : '请解锁屏幕后执行'} · 已安装：{status?.installed?.map(channelLabel).join('、') || '尚未检测到渠道 App'}。回复通知未开启不影响发送。</Text>
          </>}
        </View>
        <View style={styles.summary}>{[[String(pending + (job ? 1 : 0)), '待处理'], [String(completed), '本机完成'], [String(needsAction), '需处理']].map(([count, title]) => <View key={title} style={styles.stat}><Text style={styles.statNumber}>{count}</Text><Text style={styles.caption}>{title}</Text></View>)}</View>
        {!recovery && <>
        <View style={styles.sectionRow}><Text style={styles.sectionLabel}>当前任务</Text><Text style={styles.caption}>{stateLabel}</Text></View>
        <View style={styles.card}>
          {job ? <>
            <View style={styles.sectionRow}><Text style={styles.sectionLabel}>{channelLabel(job.snapshot.channel)} · {ACTIONS[job.snapshot.action || 'direct_message']}</Text><Text style={styles.badge}>待确认</Text></View>
            <Text style={styles.deviceName}>{job.snapshot.lead_name}</Text>
            <Text>本方：{job.snapshot.sender}</Text>
            <Text>发送至：{job.snapshot.target}</Text>
            {job.snapshot.subject && <Text>主题：{job.snapshot.subject}</Text>}
            <Text style={styles.message}>{job.snapshot.body}</Text>
            {job.snapshot.channel === 'gmail' && !gmailAutoSend
              ? <Text style={styles.notice}>{gmailUnsupportedHint}</Text>
              : job.snapshot.channel === 'gmail' && !isGmailAppSend(job.snapshot)
              ? <Text style={styles.notice}>旧版邮件任务无法继续，请回网页重新预览并确认。</Text>
              : button('确认执行这条消息', 'execute', () => {
                if (!ready || !senderMatches(job.snapshot, account, accounts)) throw new Error('请先核对本方账号并开启执行');
                Alert.alert('确认手机执行', `本方账号 ${job.snapshot.sender}\n发送至 ${job.snapshot.target}${job.snapshot.subject ? '\n主题 ' + job.snapshot.subject : ''}\n\n${job.snapshot.body}`, [
                  { text: '返回', style: 'cancel' },
                  { text: '执行', onPress: () => {
                    try {
                      Executor.execute(JSON.stringify(job));
                      setJob(undefined);
                      setNotice('正在目标应用执行，请保持手机解锁。返回此页查看结果，需要处理时会保留消息。');
                    } catch (e) { setNotice(String(e)); }
                  } },
                ]);
              })}
          </> : <><Text>{status?.running ? '正在执行，请保持解锁' : '暂无正在处理的任务'}</Text>{!status?.running && executionReady && !status?.autoEnabled && button('领取已确认任务', 'claim', async () => { if (!ready) throw new Error('请先完成运行检查'); await heartbeat(true); const data = await call('/claim', {}); if (!data.job) { setNotice(data.blocked || data.waiting || '暂时没有已确认任务'); return; } Executor.stage(JSON.stringify(data.job)); setJob(data.job); })}</>}
          {!job && !status?.running && <Text style={styles.small}>{pending ? `网页已确认 ${pending} 条任务，等待领取` : '网页确认消息后，手机自动领取并执行，无需逐条操作。'}</Text>}

        </View>
        </>}
        {!!entries.length && <View style={styles.card}><View style={styles.sectionRow}><Text style={styles.heading}>最近结果</Text><Pressable accessibilityRole="button" onPress={() => setTab('记录')}><Text style={styles.link}>全部记录</Text></Pressable></View>{entries.slice(0, 3).map(({j}, index) => <View key={j.id + index} style={styles.resultRow}><View style={{flex:1}}><Text style={styles.accountLabel}>{j.snapshot.lead_name}</Text><Text style={styles.caption}>{channelLabel(j.snapshot.channel)} · {recordDetail(j) || recordLabel(j)}</Text></View><Text style={[styles.badge, j.outcome === 'sent' && styles.successBadge]}>{recordLabel(j)}</Text></View>)}</View>}
      </>}
      {tab === '设备' && !panel && <>
        <View style={styles.card}><View style={styles.sectionRow}><View style={{flex:1}}><Text style={styles.deviceName}>{savedLabel}</Text><Text style={styles.small}>{paired ? '已绑定 Beacon' : '尚未配对'}</Text></View><Pressable accessibilityRole="button" onPress={() => setPanel('connection')}><Text style={styles.link}>编辑</Text></Pressable></View>{row('平台连接', platformLabel, () => setPanel('connection'))}{row('执行状态', stateLabel, () => setPanel('permissions'))}{row('连接详情', connectedAt || '尚未通信', () => setPanel('connection'))}</View>
        <View style={styles.sectionRow}>
          <Text style={styles.sectionLabel}>渠道账号</Text>
          <Pressable accessibilityRole="button" onPress={() => setPanel('accounts')}><Text style={styles.link}>管理全部</Text></Pressable>
        </View>
        <View style={styles.card}>
          {channelRows(status?.installed ?? [], account, accounts, gmail, gmailAutoSend).map(c =>
            <Pressable accessibilityRole="button" key={c.id} style={styles.accountRow}
              onPress={() => { setSelectedChannel(c.id); setPanel('accounts'); }}>
              {platformBadge(c.id)}
              <View style={{flex:1}}>
                <Text style={styles.accountLabel}>{c.label}</Text>
                {c.id === 'gmail' && !gmailAutoSend ? <>
                  <Text style={[styles.caption, {color: RED}]}>{c.caption}</Text>
                  <Text style={styles.caption}>{GMAIL_UNSUPPORTED_REASON}</Text>
                </> : <Text style={styles.caption} numberOfLines={1}>{c.caption}</Text>}
              </View>
              <Text style={styles.caption}>{c.installed ? '已安装' : '未安装'}</Text>
            </Pressable>)}
          <Text style={styles.caption}>请在对应 App 中登录本人的工作账号。</Text>
        </View>
        <View style={styles.card}>{row('运行权限', '无障碍 · ' + accessibilityLabel(status), () => setPanel('permissions'))}{row('客户回复通知', '权限与监听设置', () => setPanel('notifications'))}{row('关于手机助手', '版本与版权', () => setPanel('about'))}</View>
      </>}
      {tab === '设备' && !!panel && <>
        <Pressable accessibilityRole="button" onPress={() => fromTasks ? setTab('任务') : setPanel('')} style={styles.back}>
          <Text style={styles.link}>{fromTasks ? '返回任务' : '返回设备'}</Text>
        </Pressable>
        <Text style={styles.pageHeading}>{panelTitles[panel] || '设备设置'}</Text>
        {panel === 'connection' && <View style={styles.card}><Text style={styles.heading}>Beacon 平台 · {platformLabel}</Text><Text style={styles.small}>{status?.connectionService ? '后台连接服务已开启，退出页面后继续待命。' : '后台连接服务未运行，请重新连接。'}</Text>{!status?.notificationPermission && button('允许显示连接通知', 'notify-permission', () => Executor.notificationPermission(), true)}<Text style={styles.small}>后台稳定性：在系统应用设置中允许后台运行／自启动，并将省电策略设为无限制。锁屏时保持连接，等待解锁再执行；强行停止后需重新打开。</Text>{button('后台运行设置', 'background-settings', () => Executor.backgroundSettings(), true)}<Text style={styles.small}>平台地址（切换 Wi-Fi／热点后，填写电脑当前 IP）</Text><TextInput accessibilityLabel="平台地址" style={styles.input} value={server} onChangeText={setServer} keyboardType="url" autoCapitalize="none" autoCorrect={false} />{paired && server.trim() !== Executor.credentials().server && button('验证并更新地址', 'update-address', updateAddress, true)}{!!connectedAt && <Text style={styles.small}>最近通信：{connectedAt}</Text>}{!!connectionError && <Text accessibilityRole="alert" style={styles.notice}>{connectionError}</Text>}{paired && <><Text style={styles.small}>执行：{stateLabel}。平台连接成功不等于已开启执行。</Text>{button(connected ? '检查连接' : '重新连接', 'ping', reconnect, true)}{!connectionPaused && button('断开连接', 'disconnect', disconnect, true)}{button('切换 Beacon 平台', 'switch', () => setSwitching(v => !v), true)}{button('解除绑定', 'unbind', () => Alert.alert('解除平台绑定？', '清除当前平台凭据，社媒账号资料保留。', [{text:'取消',style:'cancel'},{text:'解除绑定',style:'destructive',onPress:() => void action('unbind-confirm', unbind)}]), true)}</>}
        {(!paired || switching) && <>
        <Text>在电脑网页“设置 → 手机执行”点击“绑定新手机”。</Text>
        <PairingScanner disabled={!!busy || !!status?.running} onScanned={p => { setTicket(p); setManual(false); setNotice('已识别配对码，请核对服务器与绑定账号后确认。'); }} />
        {ticket && <View style={styles.message}><Text style={styles.heading}>确认绑定</Text><Text>服务器：{ticket.server}</Text><Text>绑定账号：{ticket.owner}</Text>
          <Text style={styles.small}>仅绑定到此账号，不开启执行或发送消息。{paired ? '确认后将替换手机当前保存的连接。' : ''}</Text>
          {button('确认绑定', 'scan-pair', async () => { const p = parsePairingTicket(JSON.stringify(ticket)); await pairDevice(p.server, p.code); setTicket(undefined); })}
          {button('取消', 'scan-cancel', () => setTicket(undefined), true)}
        </View>}
        <Pressable onPress={() => { if (ticket) setServer(ticket.server); setManual(v => !v); setTicket(undefined); }}><Text style={{ color: RED }}>{manual ? '收起手动配对' : '无法扫码？手动配对'}</Text></Pressable>
        {manual && <>
          <Text style={styles.small}>本地优先使用同一 Wi-Fi 下电脑的 IP，例如 http://192.168.1.100:8000；云端填写 HTTPS 地址，无需 USB。</Text>
          <TextInput style={styles.input} placeholder="服务器地址" value={server} onChangeText={setServer} keyboardType="url" autoCapitalize="none" autoCorrect={false} />
          {button('USB 调试备用地址', 'usb-address', () => setServer('http://127.0.0.1:8000'), true)}
          <TextInput style={styles.input} placeholder="6 位数字配对码" value={code} onChangeText={setCode} keyboardType="number-pad" autoCapitalize="none" autoCorrect={false} />
          {button('配对', 'pair', () => pairDevice(server, code))}
        </>}
        </>}
        {field('手机名称', label, setLabel)}
        <Text style={styles.small}>系统设备名称：{status?.deviceName || '读取中'}</Text>
        {paired && button('保存手机名称', 'save-label', async () => { if (!label.trim()) throw new Error('请填写手机名称'); await heartbeat(ready, label.trim()); setSavedLabel(label.trim()); setNotice('手机名称已同步到 Beacon。'); }, true)}

        </View>}
        {panel === 'accounts' && <View style={styles.card}>
        <Text style={styles.heading}>渠道账号</Text>
        <Text style={styles.small}>执行时使用对应 App 的当前账号。请在 App 中登录或切换工作账号。</Text>
        <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 8 }}>{CHANNELS.map(c => <Pressable key={c.id} onPress={() => setSelectedChannel(c.id)} style={{ padding: 9, borderRadius: 8, backgroundColor: selectedChannel === c.id ? '#fff0f0' : '#f5f5f5' }}><Text style={{ color: selectedChannel === c.id ? RED : '#333' }}>{c.label}</Text></Pressable>)}</View>
        <Text>{status?.installed?.includes(selectedChannel) ? '✓ 已安装' : '○ 未检测到应用'} · {channelLabel(selectedChannel)}</Text>
        {selectedChannel === 'gmail' && <>
          <Text style={styles.small}>{!gmailAutoSend ? gmailUnsupportedHint : hasGmail
            ? gmailInstruction
            : '请先安装 Gmail 并登录本人的工作账号。'}</Text>
          {gmail && <>
            <Text selectable style={styles.accountLabel}>旧版账号记录 · {gmail.address}</Text>
            <Text style={styles.small}>这条旧记录不影响当前发件账号。</Text>
            {button('清除旧版账号记录', 'forget-gmail', () => clearGmailIdentity(gmail), true)}
          </>}
        </>}
        {isSocialChannel(selectedChannel) && <>
        {button('识别当前账号', 'identify-account', async () => {
          if (job || status?.running) throw new Error('请先处理当前任务，再识别账号');
          setAccountCandidate(undefined);
          const result = JSON.parse(await Executor.inspectAccount(selectedChannel));
          if (result.channel !== selectedChannel || !result.identity) throw new Error('没有获得明确账号，本次未保存');
          setAccountCandidate(result);
        }, true)}
        <Text style={styles.caption}>打开本方资料页读取账号。规则识别失败时，将资料页顶部文字交给 Beacon AI 辅助识别；不上传截图，不读取聊天，不发送消息。</Text>
        {accountCandidate?.channel === selectedChannel && <View style={styles.message}><Text style={styles.heading}>请确认识别结果</Text><Text>{channelLabel(accountCandidate.channel)} · {accountCandidate.identity}</Text><Text style={styles.caption}>{accountCandidate.source === 'ai' ? `AI 辅助 · ${accountCandidate.model || '当前模型'} · ` : '规则识别 · '}读取时间：{new Date(accountCandidate.observed_at).toLocaleString()}</Text>
          {button('确认并保存账号', 'accept-account', async () => {
            const value = accountCandidate.identity.trim();
            const next = {...accounts, [accountCandidate.channel]: value};
            if (accountCandidate.channel === 'whatsapp') { Executor.rememberAccount(value); setAccount(value); }
            Executor.rememberAccounts(JSON.stringify(next)); setAccounts(next); setReady(false); setAccountCandidate(undefined);
            setNotice('识别结果已确认并保存。请回任务页重新检查，再执行任务。');
          })}
          {button('放弃本次结果', 'discard-account', () => setAccountCandidate(undefined), true)}
        </View>}
        {selectedChannel === 'whatsapp' ? <>{field('本方电话号码（可选，含国家区号）', account, v => { setReady(false); setAccount(v); })}{button('保存 WhatsApp 号码', 'save-accounts', () => { Executor.rememberAccount(account); setNotice('号码已保存，请回工作台连接检查。'); }, true)}<Text style={styles.small}>留空使用 WhatsApp 当前登录账号，号码仅用于记录及本人会话识别。</Text></> : <>{field(CHANNELS.find(c => c.id === selectedChannel)?.hint || '账号名称或主页链接（可选）', accounts[selectedChannel] || '', v => { setReady(false); setAccounts(old => ({ ...old, [selectedChannel]: v })); })}{button('保存账号记录', 'save-accounts', () => { Executor.rememberAccounts(JSON.stringify(socialAccounts(accounts))); setNotice('账号记录已保存。请在官方 App 核对当前登录身份，再连接检查。'); }, true)}<Text style={styles.small}>可识别资料页后确认保存，也可手动记录。留空仍使用当前 App 账号；切换账号后请重新识别。</Text></>}
        </>}
        <Text style={styles.small}>设备凭据由 Android 安全存储加密保存。</Text>
        </View>}
        {panel === 'permissions' && <>
          <PermissionGuide status={status} paired={paired} showHelp={params.from === 'help'} onRefresh={inspect}
            onDone={() => paired ? setTab('任务') : setPanel('connection')} />
          <View style={styles.card}>
            <Text style={styles.heading}>其他运行条件</Text>
            {row('平台连接', platformLabel + ' · 查看', () => setPanel('connection'))}
            <Text style={styles.small}>{!status ? '正在检查手机状态' : status.unlocked ? '屏幕已解锁' : '执行前请先解锁屏幕'}</Text>
            <Text style={styles.small}>已安装渠道　{status?.installed.map(channelLabel).join('、') || '尚未检测到渠道 App'}</Text>
            {row('客户回复通知 · 可选', replyPermission ? '已授权 · 查看' : '未开启 · 查看', () => setPanel('notifications'))}
          </View>
        </>}
        {panel === 'notifications' && (paired ? <ReplyNotifications /> : <View style={styles.card}><Text style={styles.small}>请先绑定手机，再设置回复通知。</Text>{button('绑定手机', 'go-pair', () => setPanel('connection'), true)}</View>)}
        {panel === 'about' && <View style={styles.card}><Image source={require('./assets/brand/logo.png')} style={{width:80,height:52,alignSelf:'center'}} resizeMode="contain" accessibilityLabel="小当家" /><Text style={styles.heading}>Beacon 手机助手</Text><Text style={styles.small}>版本 {expo.version} · 手机执行终端</Text><Text style={styles.small}>请在对应 App 中登录本人的工作账号。{gmailAutoSend ? '网页确认后，手机通过 Gmail 或社媒 App 自动发送并回填执行结果。' : gmailUnsupportedHint}</Text>
          <Text style={styles.small}>邮件回复请在 Gmail 查看。如果邮件结果待核对，{gmailReviewHint}</Text>
          <Text style={styles.copyright}>© {new Date().getFullYear()} 南京小当家文化咨询有限公司</Text></View>}
      </>}
      {tab === '记录' && <>
        <View style={styles.filters}>{['全部', '已完成', '需处理'].map(f => <Pressable accessibilityRole="button" accessibilityState={{selected:recordFilter === f}} key={f} onPress={() => setRecordFilter(f)} style={[styles.filter,recordFilter === f && styles.selectedFilter]}><Text style={[styles.filterText,recordFilter === f && {color:RED}]}>{f}</Text></Pressable>)}</View>
        <View style={styles.sectionRow}><Text style={styles.sectionLabel}>本机最近记录</Text><Text style={styles.caption}>{records.length} 条</Text></View>
        {records.length ? records.map(({raw,j}) => <View key={j.id} style={styles.card}>
          <Pressable accessibilityRole="button" accessibilityState={{expanded:expandedRecord === j.id}} onPress={() => setExpandedRecord(expandedRecord === j.id ? undefined : j.id)} style={styles.recordHeader}>{platformBadge(j.snapshot?.channel || 'whatsapp')}<View style={{flex:1}}><Text style={styles.accountLabel}>{j.snapshot?.lead_name || '未命名客户'}</Text><Text style={styles.caption}>{channelLabel(j.snapshot?.channel)} · {isLegacyGmailDraft(j.snapshot) ? '旧版预填邮件' : ACTIONS[j.snapshot?.action || 'direct_message']}</Text></View><Text style={[styles.badge, ['sent','request_submitted'].includes(j.outcome || '') && styles.successBadge]}>{recordLabel(j)}</Text></Pressable>
          <View style={styles.sectionRow}><Text style={styles.caption}>{j.reported ? j.outcome === 'unknown' ? '已上传记录，实际结果以网页核对为准' : '已回填 Beacon' : '尚未回填'}</Text><Text style={styles.caption}>{j.updated_at ? '更新于 ' + new Date(j.updated_at).toLocaleString() : '历史时间未记录'}</Text></View>
          {expandedRecord === j.id && <>{j.snapshot?.channel === 'gmail' && <Text selectable style={styles.small}>发件人：{gmailHistorySender(j.snapshot, j.verified_sender)} · 主题：{j.snapshot.subject}</Text>}<Text selectable style={styles.small}>收件人：{j.snapshot?.target}</Text><Text style={styles.message}>{j.snapshot?.body}</Text>{!!recordDetail(j) && <Text style={styles.small}>{recordDetail(j)}</Text>}{j.navigation_history?.map((step, index) => <Text key={index} style={styles.caption}>{index + 1}. {step}</Text>)}
        {j.snapshot?.channel === 'gmail' && j.outcome === 'unknown' && needsAttention(j, reviews) && <Text style={styles.small}>{gmailReviewHint}</Text>}
        {j.snapshot?.channel === 'gmail' && j.outcome === 'needs_action' && !isGmailAppSend(j.snapshot) && <Text style={styles.small}>旧版邮件任务请先核对 Gmail 中的实际记录。确认未发送后，在网页重新预览并确认。</Text>}
        {j.reported && j.snapshot?.channel !== 'gmail' && <>
          {button('打开目标应用处理', 'open-' + j.id, () => Executor.openTarget(raw), true)}
          {j.outcome !== 'unknown' && button('复制本次消息', 'copy-' + j.id, () => { Executor.copyMessage(j.snapshot.body); setNotice('已复制消息。请核对目标后人工处理，并在网页记录实际结果。'); }, true)}
          {button('记录客户回复', 'reply-' + j.id, () => { setReplyJob(j.id); setReply(''); }, true)}
          {replyJob === j.id && <>
            <Text style={styles.small}>只记录该目标发来的真实回复。读取当前聊天需先在官方 App 打开正确会话；无法识别时可手动粘贴。</Text>
            {button('打开当前聊天并读取回复', 'read-' + j.id, async () => { const rows: string[] = JSON.parse(await Executor.captureReplies(raw)); if (!rows.length) throw new Error('当前页面未找到可明确识别的客户回复，请手动粘贴'); setReply(rows.join('\n')); }, true)}
            <TextInput multiline style={[styles.input, { minHeight: 100 }]} value={reply} onChangeText={setReply} placeholder="客户回复，确认后回填" />
            {button('确认这是客户回复并回填', 'save-reply-' + j.id, async () => { if (!reply.trim()) throw new Error('请填写客户回复'); await call('/jobs/' + j.id + '/inbound', { body: reply.trim(), confirmed_incoming: true }); setReplyJob(undefined); setReply(''); setNotice('客户回复已回填，网页会更新沟通状态，可继续使用 AI 分析与起草。'); })}
            {button('取消', 'cancel-reply-' + j.id, () => setReplyJob(undefined), true)}
          </>}
        </>}
          </>}
        </View>) : <View style={styles.empty}><Text style={styles.emptySymbol}>◷</Text><Text style={styles.heading}>暂无{recordFilter === '全部' ? '执行' : recordFilter}记录</Text><Text style={styles.small}>手机执行结果会显示在这里。</Text></View>}
      </>}
    </ScrollView>
    <View style={styles.bottomNav}>{[{name:'任务',icon:'clipboard-outline' as const},{name:'记录',icon:'time-outline' as const},{name:'设备',icon:'phone-portrait-outline' as const}].map(item => <Pressable accessibilityRole="tab" accessibilityState={{selected:tab === item.name}} accessibilityLabel={item.name} key={item.name} style={styles.navItem} onPress={() => setTab(item.name)}><Ionicons name={item.icon} size={23} color={tab === item.name ? RED : '#8a857e'} /><Text style={[styles.navLabel,tab === item.name && {color:RED,fontWeight:'600'}]}>{item.name}</Text></Pressable>)}</View>
  </SafeAreaView>;
}
const styles = StyleSheet.create({
  workCard:{alignItems:'center',paddingVertical:22,gap:16,backgroundColor:'#fff',borderRadius:22,borderWidth:1,borderColor:'#edeae5'},workCircle:{width:176,height:176,borderRadius:88,backgroundColor:RED,alignItems:'center',justifyContent:'center',gap:8,elevation:3},workGreen:{backgroundColor:'#278451'},workPaused:{backgroundColor:'#777e79'},workTitle:{fontSize:25,fontWeight:'700',color:'#fff'},workSubtitle:{fontSize:11,color:'#fff'},workHint:{fontSize:13,lineHeight:21,color:'#77736b',textAlign:'center',paddingHorizontal:18},resultRow:{flexDirection:'row',alignItems:'center',gap:12,paddingVertical:9,borderBottomWidth:1,borderBottomColor:'#f1eeea'},
  root: {flex:1,backgroundColor:'#fff'}, topBar: {height:60,paddingHorizontal:20,flexDirection:'row',justifyContent:'space-between',alignItems:'center',backgroundColor:'#fff'}, brandRow:{flexDirection:'row',alignItems:'center',gap:9},logo:{width:38,height:29},title:{fontSize:20,fontWeight:'700',color:'#232321'},statusChip:{flexDirection:'row',alignItems:'center',gap:6,minHeight:44},statusDot:{width:6,height:6,borderRadius:3},statusText:{fontSize:12},content:{padding:18,gap:14,paddingBottom:30},bottomNav:{flexDirection:'row',borderTopWidth:1,borderTopColor:'#eae7e1',backgroundColor:'#fff',paddingTop:7,paddingBottom:5},navItem:{flex:1,minHeight:54,alignItems:'center',justifyContent:'center',gap:4},navIcon:{fontSize:25,lineHeight:27,color:'#8a857e'},navLabel:{fontSize:11,color:'#8a857e'},card:{backgroundColor:'#fff',padding:17,borderRadius:17,gap:13,borderWidth:1,borderColor:'#edeae5'},heading:{fontSize:17,fontWeight:'600',color:'#272724'},pageHeading:{fontSize:23,fontWeight:'700',color:'#272724'},deviceName:{fontSize:21,fontWeight:'700',color:'#272724'},small:{fontSize:13,color:'#7e7971',lineHeight:21},caption:{fontSize:11,color:'#918a81',lineHeight:17},summary:{flexDirection:'row',paddingVertical:17,borderRadius:15,backgroundColor:'#fff',borderWidth:1,borderColor:'#edeae5'},stat:{flex:1,alignItems:'center',gap:6},statNumber:{fontSize:25,fontWeight:'600',color:'#272724'},sectionRow:{flexDirection:'row',alignItems:'center',justifyContent:'space-between',gap:12},sectionLabel:{fontSize:12,color:'#8a857d',fontWeight:'600'},settingRow:{minHeight:47,flexDirection:'row',alignItems:'center',justifyContent:'space-between',gap:12,borderBottomWidth:1,borderBottomColor:'#f1eeea'},rowTitle:{fontSize:13,color:'#35332f'},rowDetail:{fontSize:12,color:'#8a857d',flexShrink:1,textAlign:'right'},back:{minHeight:34,justifyContent:'center'},link:{fontSize:13,color:'#b62b35',paddingVertical:6},accountRow:{flexDirection:'row',alignItems:'center',gap:10,paddingVertical:10,borderBottomWidth:1,borderBottomColor:'#f0ece7'},accountLabel:{fontSize:14,fontWeight:'600',color:'#2b2926',marginBottom:4},platformIcon:{width:34,height:34,borderRadius:10,alignItems:'center',justifyContent:'center'},platformLetter:{fontSize:18,fontWeight:'700'},recordHeader:{flexDirection:'row',alignItems:'center',gap:11,minHeight:44},badge:{fontSize:11,color:'#8f692d',backgroundColor:'#fff3e1',borderRadius:6,padding:6,overflow:'hidden'},successBadge:{color:'#38724d',backgroundColor:'#edf5ef'},filters:{flexDirection:'row',gap:8},filter:{paddingVertical:9,paddingHorizontal:14,borderRadius:9,borderWidth:1,borderColor:'#e9e5df',backgroundColor:'#fff'},selectedFilter:{backgroundColor:'#fff0f0',borderColor:'#f3d5d5'},filterText:{fontSize:12,color:'#848078'},empty:{alignItems:'center',paddingVertical:35,gap:10},emptySymbol:{fontSize:38,color:'#bbb4aa'},input:{padding:12,borderWidth:1,borderColor:'#e2ded7',borderRadius:10,fontSize:15,color:'#2b2926'},button:{minHeight:46,padding:13,borderRadius:11,backgroundColor:RED,alignItems:'center',justifyContent:'center'},secondary:{backgroundColor:'#f5f4f1',borderWidth:1,borderColor:'#e9e5df'},buttonText:{color:'#fff',fontWeight:'600',fontSize:14},notice:{backgroundColor:'#fff4df',color:'#856127',padding:14,borderRadius:11,fontSize:13,lineHeight:21},message:{backgroundColor:'#f7f6f3',color:'#5d5b57',padding:14,borderRadius:10,fontSize:14,lineHeight:23},copyright:{color:'#9a948a',fontSize:11,textAlign:'center',lineHeight:19}
});
