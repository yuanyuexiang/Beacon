export const CHANNELS = [
  { id: 'whatsapp', label: 'WhatsApp', hint: '+国家区号与电话号码' },
  { id: 'facebook', label: 'Facebook / Messenger', hint: '本方主页链接或账号名称' },
  { id: 'instagram', label: 'Instagram', hint: '本方 @用户名或主页链接' },
  { id: 'thunderbird', label: 'Thunderbird' },
  { id: 'linkedin', label: 'LinkedIn', hint: '本方个人主页链接' },
  { id: 'tiktok', label: 'TikTok', hint: '本方 @用户名或主页链接' },
  { id: 'youtube', label: 'YouTube', hint: '本方频道链接或 @名称' },
  { id: 'x', label: 'X', hint: '本方 @用户名或主页链接' },
];
export const channelLabel = (channel = 'whatsapp') => channel === 'gmail' ? 'Gmail' : CHANNELS.find(c => c.id === channel)?.label || channel;

// Gmail 仅保留历史。两种邮件应用都不采集通知或本方账号备注。
export const isMailChannel = (channel?: string) => channel === 'thunderbird' || channel === 'gmail';
export const SOCIAL_CHANNELS = CHANNELS.filter(c => !isMailChannel(c.id));
export const isSocialChannel = (channel: string) => SOCIAL_CHANNELS.some(c => c.id === channel);
export function socialAccounts(accounts: Record<string, string>) {
  return Object.fromEntries(Object.entries(accounts).filter(([id, value]) => isSocialChannel(id) && value.trim()));
}

export type SenderSnapshot = { channel?: string; protocol?: number; sender: string; sender_mode?: string; engine?: string; action?: string };
export const PHONE_PROTOCOL = 8;
const THUNDERBIRD_SENDER = 'Thunderbird 当前账号';

export function isThunderbirdSend(snapshot?: SenderSnapshot) {
  return snapshot?.channel === 'thunderbird' && snapshot.protocol === PHONE_PROTOCOL &&
    snapshot.engine === 'thunderbird-app-v1' && snapshot.action === 'send_email' &&
    snapshot.sender_mode === 'current_app' && snapshot.sender === THUNDERBIRD_SENDER;
}

// 协议 6 仅用于展示历史预填记录，绝不能转成自动发送。
export function isLegacyGmailDraft(snapshot?: SenderSnapshot) {
  return snapshot?.channel === 'gmail' && snapshot.protocol === 6 &&
    snapshot.engine === 'gmail-compose-v3' && snapshot.action === 'send_email' && snapshot.sender_mode === 'manual_confirm';
}

export function channelRows(installed: string[], whatsapp: string, accounts: Record<string, string>) {
  return CHANNELS.flatMap(({ id, label }) => {
    const present = installed.includes(id);
    const name = id === 'whatsapp' ? whatsapp : isMailChannel(id) ? undefined : accounts[id];
    if (!present && !name) return [];
    return [{ id, label, installed: present, caption: name || '使用 App 当前账号' }];
  });
}

export function senderMatches(snapshot: SenderSnapshot, whatsapp: string, accounts: Record<string, string>) {
  // 旧邮件确认的是另一种执行方式，升级后须回网页重新预览。
  if (isMailChannel(snapshot.channel) || snapshot.action === 'send_email') return isThunderbirdSend(snapshot);
  if (snapshot.sender_mode === 'current_app') return true;
  return snapshot.sender === (!snapshot.channel || snapshot.channel === 'whatsapp' ? whatsapp : accounts[snapshot.channel]);
}

export function mailHistorySender(snapshot: SenderSnapshot, verifiedSender?: string) {
  if (snapshot.channel === 'thunderbird') return THUNDERBIRD_SENDER;
  if (snapshot.channel === 'gmail' && snapshot.protocol === 7) return 'Gmail 当前登录账号';
  if (isLegacyGmailDraft(snapshot)) return '以 Gmail 实际发件账号为准';
  if (verifiedSender) return verifiedSender;
  return snapshot.sender_mode === 'current_app' ? '未核对' : snapshot.sender;
}
export const ACTIONS: Record<string, string> = { send_email: '发送邮件', direct_message: '发送私信', message_request: '提交消息请求', connection_request: '申请连接', inmail: '发送 InMail', contact_discovery: '查看频道联系入口' };
