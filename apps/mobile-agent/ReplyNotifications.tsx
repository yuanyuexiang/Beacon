import React, { useEffect, useState } from 'react';
import { AppState, Pressable, StyleSheet, Text, View } from 'react-native';
import Executor from './modules/beacon-executor';
import { RestrictedHelp } from './PermissionGuide';
import { SOCIAL_CHANNELS, isSocialChannel } from './lib/channels';

export default function ReplyNotifications() {
  const [status, setStatus] = useState<ReturnType<typeof Executor.notificationStatus>>(() => Executor.notificationStatus());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  function refresh() { try { setStatus(Executor.notificationStatus()); } catch (e) { setError(String(e)); } }
  useEffect(() => {
    const timer = setInterval(refresh, 3000);
    const sub = AppState.addEventListener('change', state => { if (state === 'active') refresh(); });
    return () => { clearInterval(timer); sub.remove(); };
  }, []);
  const [settingsFailed, setSettingsFailed] = useState(false);
  function showNotifications() {
    setSettingsFailed(false);
    try { Executor.notificationSettings(); }
    catch { setSettingsFailed(true); }
  }
  const channels: string[] = status ? JSON.parse(status.channels).filter(isSocialChannel) : [];
  function toggle(channel: string) {
    try { Executor.notificationChannels(JSON.stringify(channels.includes(channel) ? channels.filter(c => c !== channel) : [...channels, channel])); refresh(); }
    catch (e) { setError(String(e)); }
  }
  return <View style={styles.card}>
    <Text style={styles.heading}>客户回复通知</Text>
    <Text>先在下方选择 Facebook 等渠道，再给“Beacon 手机助手”开启系统通知使用权。系统列表中不需要找 Facebook。只处理开启之后的新消息，不读取通知历史或自动回复。</Text>
    <Text>注意：开启后，所选渠道的新单聊通知（包括私人聊天）都会上传到 Beacon，仅你本人可见；未关联的通知 3 天后自动删除，点“忽略”会立即清除正文。私人与工作共用账号时，请只开启需要的渠道。</Text>
    <Text>首次回复在网页“触达任务与回复 → 手机回复”关联门店；稳定会话后续回复可自动回填。群聊和汇总通知不回填。</Text>
    <Text>系统权限：{status?.granted ? '已开启' : '未开启'} · 监听服务：{status?.connected ? '已连接' : '等待系统连接'} · 待上传：{status?.pending || 0}</Text>
    <Text>最近捕获：{status?.captured ? new Date(status.captured).toLocaleString() + ' · ' + status.captureSource : '尚未捕获新回复'} · 最近同步：{status?.synced ? new Date(status.synced).toLocaleString() : '尚未同步'}</Text>
    <Text>{status?.pageStatus}</Text>
    <View style={styles.channels}>{SOCIAL_CHANNELS.map(c => <Pressable accessibilityRole="checkbox" accessibilityState={{ checked: channels.includes(c.id) }} key={c.id} style={[styles.choice, channels.includes(c.id) && styles.selected]} onPress={() => toggle(c.id)}><Text>{channels.includes(c.id) ? '✓ ' : '○ '}{c.label}</Text></Pressable>)}</View>
    {!channels.length && <Text>监听已关闭。请按需选择渠道。</Text>}
    <Text style={styles.small}>邮件回复请在 Gmail 中查看，手机助手不读取邮件通知。</Text>
    <Pressable accessibilityRole="button" style={styles.button} onPress={showNotifications}>
      <Text style={styles.white}>{status?.granted ? '管理通知使用权' : '打开通知使用权设置'}</Text>
    </Pressable>
    {settingsFailed && <Text accessibilityRole="alert">请在手机「设置」中搜索「通知使用权」，选择 Beacon 手机助手。</Text>}
    {!status?.granted && <RestrictedHelp destination="通知使用权设置" />}
    <Pressable disabled={busy || !status?.granted || !channels.length} style={styles.choice} onPress={async () => { setBusy(true); try { await Executor.syncNotifications(); refresh(); } finally { setBusy(false); } }}><Text>{busy ? '同步中…' : '同步待上传通知'}</Text></Pressable>
    {!!channels.length && <Pressable style={styles.choice} onPress={() => { Executor.notificationChannels('[]'); refresh(); }}><Text>关闭监听并清除本机待上传通知</Text></Pressable>}
    {!!(error || status?.error) && <Text>{error || status?.error}</Text>}
    <Text style={styles.small}>开启渠道后，已执行任务的正确聊天页面也会尝试捕获新回复；仅采集本次任务发出消息之后、可明确识别的回复；其他历史消息可从“记录”手动回填。通知隐藏正文或系统限制后台时仍可能漏收。更换社媒登录账号前，请在网页解除旧会话关联。不会触发发送。</Text>
  </View>;
}
const styles = StyleSheet.create({ card: { padding: 20, borderRadius: 16, backgroundColor: '#fff', gap: 12 }, heading: { fontSize: 19, fontWeight: '700' }, small: { color: '#777', lineHeight: 21 }, channels: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 }, choice: { borderWidth: 1, borderColor: '#ddd', borderRadius: 8, padding: 12 }, selected: { backgroundColor: '#fff3f3', borderColor: '#cf010e' }, button: { backgroundColor: '#cf010e', borderRadius: 8, padding: 14, alignItems: 'center' }, white: { color: '#fff', fontWeight: '600' } });
