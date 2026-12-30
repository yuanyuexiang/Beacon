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

// Gmail 仅通过写信页核对发件人，不接受昵称或主页记录，也不采集通知。
export const SOCIAL_CHANNELS = CHANNELS.filter(c => c.id !== 'gmail');
export const isSocialChannel = (channel: string) => SOCIAL_CHANNELS.some(c => c.id === channel);
export function socialAccounts(accounts: Record<string, string>) {
  return Object.fromEntries(Object.entries(accounts).filter(([id, value]) => isSocialChannel(id) && value.trim()));
}

export type GmailIdentity = { address: string; revision: string };
export type SenderSnapshot = { channel?: string; protocol?: number; sender: string; sender_mode?: string };

export function channelRows(installed: string[], whatsapp: string, accounts: Record<string, string>, gmail?: GmailIdentity) {
  return CHANNELS.flatMap(({ id, label }) => {
    const present = installed.includes(id);
    const name = id === 'whatsapp' ? whatsapp : id === 'gmail' ? undefined : accounts[id];
    // 让暂时卸载 Gmail 的用户仍能进入账号页清除旧记录。设备概览不展示发件邮箱。
    if (!present && !name && !(id === 'gmail' && gmail)) return [];
    return [{ id, label, installed: present, caption: name || '使用 App 当前账号' }];
  });
}

export function senderMatches(snapshot: SenderSnapshot, whatsapp: string, accounts: Record<string, string>, gmail?: GmailIdentity) {
  if (snapshot.channel === 'gmail') {
    // 旧任务仍须使用原来的发件地址。新任务由原生执行器在填写客户信息前核对实际账号。
    if (snapshot.protocol === 4) return !!gmail && snapshot.sender === gmail.address;
    return snapshot.protocol === 5 && snapshot.sender_mode === 'current_app';
  }
  if (snapshot.sender_mode === 'current_app') return true;
  return snapshot.sender === (!snapshot.channel || snapshot.channel === 'whatsapp' ? whatsapp : accounts[snapshot.channel]);
}

export function gmailHistorySender(snapshot: SenderSnapshot, verifiedSender?: string) {
  if (verifiedSender) return verifiedSender;
  return snapshot.sender_mode === 'current_app' ? '未核对' : snapshot.sender;
}
export const ACTIONS: Record<string, string> = { send_email: '发送邮件', direct_message: '发送私信', message_request: '提交消息请求', connection_request: '申请连接', inmail: '发送 InMail', contact_discovery: '查看频道联系入口' };
