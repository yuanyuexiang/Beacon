export const CHANNELS = [
  { id: 'whatsapp', label: 'WhatsApp', hint: '+国家区号与电话号码' },
  { id: 'facebook', label: 'Facebook / Messenger', hint: '本方主页链接或账号名称' },
  { id: 'instagram', label: 'Instagram', hint: '本方 @用户名或主页链接' },
  { id: 'gmail', label: 'Gmail' },
  { id: 'linkedin', label: 'LinkedIn', hint: '本方个人主页链接' },
  { id: 'tiktok', label: 'TikTok', hint: '本方 @用户名或主页链接' },
  { id: 'youtube', label: 'YouTube', hint: '本方频道链接或 @名称' },
  { id: 'x', label: 'X', hint: '本方 @用户名或主页链接' },
];
export const channelLabel = (channel = 'whatsapp') => CHANNELS.find(c => c.id === channel)?.label || channel;

// Gmail 使用 App 当前账号，不保存本方账号备注，也不采集邮件通知。
export const SOCIAL_CHANNELS = CHANNELS.filter(c => c.id !== 'gmail');
export const isSocialChannel = (channel: string) => SOCIAL_CHANNELS.some(c => c.id === channel);
export function socialAccounts(accounts: Record<string, string>) {
  return Object.fromEntries(Object.entries(accounts).filter(([id, value]) => isSocialChannel(id) && value.trim()));
}

export type GmailIdentity = { address: string; revision: string };
export const GMAIL_UNSUPPORTED = '这台手机不支持 Gmail 自动发送';
export const GMAIL_UNSUPPORTED_REASON = '系统保护写信页，助手无法核对收件人和内容。';

// 仅当前配对设备明确报告不支持时显示提示，不依赖机型、安装状态或旧邮箱记录。
export function gmailDeviceState(profile?: { gmail?: GmailIdentity | null; gmail_auto_send?: boolean }) {
  return { identity: profile?.gmail ?? undefined, autoSend: profile?.gmail_auto_send !== false };
}

export type SenderSnapshot = { channel?: string; protocol?: number; sender: string; sender_mode?: string; engine?: string; action?: string };
export const PHONE_PROTOCOL = 7;

export function isGmailAppSend(snapshot?: SenderSnapshot) {
  return snapshot?.channel === 'gmail' && snapshot.protocol === PHONE_PROTOCOL &&
    snapshot.engine === 'gmail-app-v4' && snapshot.action === 'send_email' && snapshot.sender_mode === 'current_app';
}

// 协议 6 仅用于展示历史预填记录，绝不能转成自动发送。
export function isLegacyGmailDraft(snapshot?: SenderSnapshot) {
  return snapshot?.channel === 'gmail' && snapshot.protocol === 6 &&
    snapshot.engine === 'gmail-compose-v3' && snapshot.action === 'send_email' && snapshot.sender_mode === 'manual_confirm';
}

export function channelRows(installed: string[], whatsapp: string, accounts: Record<string, string>, gmail?: GmailIdentity, gmailAutoSend = true) {
  return CHANNELS.flatMap(({ id, label }) => {
    const present = installed.includes(id);
    const name = id === 'whatsapp' ? whatsapp : id === 'gmail' ? undefined : accounts[id];
    // 让暂时卸载 Gmail 的用户仍能进入账号页清除旧记录。设备概览不展示发件邮箱。
    const unsupported = id === 'gmail' && !gmailAutoSend;
    if (!present && !name && !unsupported && !(id === 'gmail' && gmail)) return [];
    return [{ id, label, installed: present, caption: unsupported ? GMAIL_UNSUPPORTED : name || '使用 App 当前账号' }];
  });
}

export function senderMatches(snapshot: SenderSnapshot, whatsapp: string, accounts: Record<string, string>) {
  // 旧邮件确认的是另一种执行方式，升级后须回网页重新预览。
  if (snapshot.channel === 'gmail') return isGmailAppSend(snapshot);
  if (snapshot.sender_mode === 'current_app') return true;
  return snapshot.sender === (!snapshot.channel || snapshot.channel === 'whatsapp' ? whatsapp : accounts[snapshot.channel]);
}

export function gmailHistorySender(snapshot: SenderSnapshot, verifiedSender?: string) {
  if (isGmailAppSend(snapshot)) return 'Gmail 当前登录账号';
  if (isLegacyGmailDraft(snapshot)) return '以 Gmail 实际发件账号为准';
  if (verifiedSender) return verifiedSender;
  return snapshot.sender_mode === 'current_app' ? '未核对' : snapshot.sender;
}
export const ACTIONS: Record<string, string> = { send_email: '发送邮件', direct_message: '发送私信', message_request: '提交消息请求', connection_request: '申请连接', inmail: '发送 InMail', contact_discovery: '查看频道联系入口' };
