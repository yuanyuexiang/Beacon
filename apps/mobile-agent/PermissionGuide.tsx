import Ionicons from '@expo/vector-icons/Ionicons';
import { openSettings } from 'expo-linking';
import React, { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import Executor, { type PhoneStatus } from './modules/beacon-executor';

type ServiceState = 'checking' | 'off' | 'waiting' | 'connected';

function serviceState(status?: PhoneStatus): ServiceState {
  if (!status) return 'checking';
  if (status.accessibility) return 'connected';
  return status.accessibilityEnabled ? 'waiting' : 'off';
}

const labels = { checking: '检查中', off: '未开启', waiting: '等待系统连接', connected: '已连接' };
export const accessibilityLabel = (status?: PhoneStatus) => labels[serviceState(status)];

type ActionProps = { title: string; onPress: () => void; secondary?: boolean };
function GuideAction({ title, onPress, secondary }: ActionProps) {
  return <Pressable accessibilityRole="button" onPress={onPress}
    style={({ pressed }) => [styles.action, secondary && styles.secondary, pressed && styles.pressed]}>
    <Text style={[styles.actionText, secondary && styles.secondaryText]}>{title}</Text>
  </Pressable>;
}

// A disabled switch alone doesn't tell us whether Android restricted the app.
export function RestrictedHelp({ destination, initiallyExpanded = false }: { destination: string; initiallyExpanded?: boolean }) {
  const [expanded, setExpanded] = useState(initiallyExpanded);
  const [failed, setFailed] = useState(false);
  async function showAppInfo() {
    setFailed(false);
    try { await openSettings(); }
    catch { setFailed(true); }
  }
  return <View style={styles.help}>
    <Pressable accessibilityRole="button" accessibilityState={{ expanded }}
      onPress={() => setExpanded(value => !value)} style={styles.helpButton}>
      <Ionicons name="help-circle-outline" size={20} color="#885519" />
      <Text style={styles.helpTitle}>开关是灰色，或提示「由受限设置控制」？</Text>
      <Ionicons name={expanded ? 'chevron-up' : 'chevron-down'} size={16} color="#885519" />
    </Pressable>
    {expanded && <View style={styles.helpBody}>
      <Text style={styles.copy}>Android 可能会限制从浏览器或本地文件安装的应用。请先确认安装包来自你信任的 Beacon 工作台，来源不明时不要授权。</Text>
      <Text style={styles.copy}>1. 打开「Beacon 手机助手」的应用信息，点右上角的「更多」或 ⋮。</Text>
      <Text style={styles.copy}>2. 如果你信任此应用，可选择「允许受限制的设置」，按系统提示确认。</Text>
      <Text style={styles.copy}>3. 返回这里，再打开「{destination}」完成设置。</Text>
      <GuideAction title="打开应用信息" onPress={showAppInfo} secondary />
      {failed && <Text accessibilityRole="alert" style={styles.warning}>无法直接打开。请长按桌面的「Beacon 手机助手」图标，选择「应用信息」。</Text>}
      <Text style={styles.hint}>找不到选项？点系统弹窗里的「了解如何获取权限」。受单位管理的手机请联系管理员。</Text>
    </View>}
  </View>;
}

type GuideProps = {
  status?: PhoneStatus;
  paired: boolean;
  showHelp: boolean;
  onDone: () => void;
  onRefresh: () => void;
};

export default function PermissionGuide({ status, paired, showHelp, onDone, onRefresh }: GuideProps) {
  const state = serviceState(status);
  const [failed, setFailed] = useState(false);
  function showServices() {
    setFailed(false);
    try { Executor.permissions(); }
    catch { setFailed(true); }
  }
  return <View style={styles.card}>
    <View style={styles.header}>
      <Ionicons name="accessibility-outline" size={23} color="#35332f" />
      <Text style={styles.title}>Beacon 手机执行</Text>
      <Text accessibilityLiveRegion="polite" style={[styles.badge, state === 'connected' && styles.success]}>
        {labels[state]}
      </Text>
    </View>
    {state === 'checking' && <>
      <Text style={styles.copy}>正在读取手机的无障碍服务状态。</Text>
      <GuideAction title="重新检查" onPress={onRefresh} secondary />
    </>}
    {state === 'off' && <>
      <Text style={styles.copy}>这是「Beacon 手机助手」的无障碍服务。开启后，助手可以读取屏幕、截屏并模拟点按，用于执行你确认的任务。</Text>
      <Text style={styles.copy}>在系统的「已下载的应用」或「已安装的服务」中，找到「Beacon 手机执行」，查看提示并决定是否开启。</Text>
      <GuideAction title="打开无障碍设置" onPress={showServices} />
      <Text style={styles.hint}>返回后会自动检查。设置权限不会启动任务。</Text>
      <RestrictedHelp destination="无障碍设置" initiallyExpanded={showHelp} />
    </>}
    {state === 'waiting' && <>
      <Text style={styles.copy}>开关已打开，无需重复授权。请稍等，系统连接后这里会自动更新。</Text>
      <Text style={styles.hint}>如果一直没有连接，请先退出正在使用的手机自动化检查工具，再到系统设置查看服务状态。</Text>
      <GuideAction title="重新检查" onPress={onRefresh} />
      <GuideAction title="查看无障碍设置" onPress={showServices} secondary />
    </>}
    {state === 'connected' && <>
      <Text style={styles.copy}>{!paired ? '无障碍服务已连接，下一步请绑定手机。'
        : status?.autoEnabled ? '无障碍服务已连接。可在任务页查看当前工作状态。'
        : '无障碍服务已连接。准备好后，回到任务页手动开始工作。'}</Text>
      <GuideAction title={paired ? '返回任务' : '前往绑定手机'} onPress={onDone} />
      <GuideAction title="管理无障碍设置" onPress={showServices} secondary />
    </>}
    {failed && <Text accessibilityRole="alert" style={styles.warning}>无法直接打开。请在手机「设置」中搜索「无障碍」，选择「Beacon 手机执行」。</Text>}
  </View>;
}

const styles = StyleSheet.create({
  card: { padding: 16, borderWidth: 1, borderColor: '#edeae5', borderRadius: 17, backgroundColor: '#fff', gap: 12 },
  header: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
  title: { color: '#272724', fontSize: 17, fontWeight: '600', flexGrow: 1 },
  badge: { color: '#845313', backgroundColor: '#fff3df', paddingHorizontal: 9, paddingVertical: 5, fontWeight: '600', fontSize: 12, borderRadius: 8 },
  success: { color: '#266240', backgroundColor: '#edf5ef' },
  copy: { color: '#38352f', fontSize: 14, lineHeight: 22 },
  hint: { color: '#706b63', fontSize: 13, lineHeight: 20 },
  warning: { color: '#9d222b', fontSize: 14, lineHeight: 22 },
  action: { minHeight: 48, padding: 12, justifyContent: 'center', alignItems: 'center', backgroundColor: '#cf010e', borderRadius: 11 },
  secondary: { backgroundColor: '#f7f6f3', borderWidth: 1, borderColor: '#e3dfd9' },
  actionText: { fontSize: 15, fontWeight: '600', color: '#fff' },
  secondaryText: { color: '#ac1520' },
  pressed: { opacity: 0.75 },
  help: { borderRadius: 12, backgroundColor: '#fff8ec' },
  helpButton: { flexDirection: 'row', alignItems: 'center', minHeight: 50, padding: 12, gap: 8 },
  helpTitle: { flex: 1, fontSize: 14, lineHeight: 21, fontWeight: '600', color: '#77480f' },
  helpBody: { paddingHorizontal: 13, paddingBottom: 14, gap: 10 },
});
