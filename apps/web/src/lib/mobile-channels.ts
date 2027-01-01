export const MOBILE_ACTIONS: Record<string, { value: string; label: string }[]> = {
  thunderbird: [{ value: 'send_email', label: '发送邮件' }],
  gmail: [{ value: 'send_email', label: '发送邮件' }],
  whatsapp: [{ value: 'direct_message', label: '发送消息' }],
  facebook: [{ value: 'direct_message', label: '发送私信' }, { value: 'message_request', label: '提交消息请求' }],
  instagram: [{ value: 'direct_message', label: '发送私信' }, { value: 'message_request', label: '提交消息请求' }],
  linkedin: [{ value: 'direct_message', label: '发送私信' }, { value: 'connection_request', label: '申请连接（手机处理）' }, { value: 'inmail', label: 'InMail（手机核对费用）' }],
  tiktok: [{ value: 'direct_message', label: '发送私信' }, { value: 'message_request', label: '提交消息请求' }],
  youtube: [{ value: 'contact_discovery', label: '查看频道联系入口' }, { value: 'direct_message', label: '已有消息会话' }],
  x: [{ value: 'direct_message', label: '发送私信' }, { value: 'message_request', label: '提交消息请求' }],
};
// Public posting is an explicit task action, never a private-message fallback.
for (const channel of ['facebook', 'instagram', 'linkedin', 'tiktok', 'youtube', 'x']) {
  MOBILE_ACTIONS[channel].push({value:'public_comment',label:'作品公开留言'});
}
export const MOBILE_LABELS: Record<string, string> = { thunderbird: 'Thunderbird', gmail: 'Gmail', whatsapp: 'WhatsApp', facebook: 'Facebook', instagram: 'Instagram', linkedin: 'LinkedIn', tiktok: 'TikTok', youtube: 'YouTube', x: 'X' };
export function pairingAddress(current: string, saved: string | null, origin: string, configured?: string): string {
  if (current.trim()) return current;
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(new URL(origin).hostname);
  return local ? saved || configured || '' : origin;
}
export type ExecutionPhone = { gmail?: {address: string; revision: string} | null; id: string; label: string; status: string; online?: boolean; capabilities?: { protocol?: number; gmail_auto_send?: boolean; installed?: string[]; accounts?: Record<string,string>; accessibility?: boolean; unlocked?: boolean | null } };
export const GMAIL_PREFILL_ENGINE = 'gmail-compose-v3';
export const GMAIL_APP_ENGINE = 'gmail-app-v4';
export const THUNDERBIRD_ENGINE = 'thunderbird-app-v1';

export function isMobileMail(platform?: string) {
  return platform === 'thunderbird' || platform === 'gmail';
}

// 新草稿按所选手机的协议决定应用。已确认邮件只按原始快照展示，旧记录无引擎时沿用 Gmail。
export function phoneMailApp(phone: ExecutionPhone) {
  return phone.capabilities?.protocol === 8 ? 'thunderbird' : 'gmail';
}

export function confirmedMailApp(engine?: string | null) {
  return engine === THUNDERBIRD_ENGINE ? 'thunderbird' : 'gmail';
}

export const GMAIL_UNSUPPORTED = '这台手机不支持 Gmail 自动发送';
export const GMAIL_UNSUPPORTED_DETAIL = '系统保护了 Gmail 写信页，助手无法核对收件人和内容。';

export function gmailAutoSendUnsupported(phone?: ExecutionPhone) {
  // 降级后服务端仍保留设备标记，旧协议继续使用自身的交接逻辑。
  return phone?.capabilities?.protocol === 7 && phone.capabilities.gmail_auto_send === false;
}

export function supportsGmailPrefill(phone: ExecutionPhone): boolean {
  return phone.capabilities?.protocol === 6;
}

export function supportsGmailAppSend(phone: ExecutionPhone): boolean {
  return phone.capabilities?.protocol === 7 && !gmailAutoSendUnsupported(phone);
}

// 历史任务按当次快照展示，不能根据手机当前版本判断是否已经打开了写信页。
export function gmailDraftOpened(engine: string | undefined | null, status: string, reason?: string | null) {
  return engine === GMAIL_PREFILL_ENGINE && status === 'unknown' && reason === 'gmail_draft_opened';
}

export function usesMailAppAccount(engine: string | undefined | null) {
  return engine === THUNDERBIRD_ENGINE || engine === GMAIL_PREFILL_ENGINE || engine === GMAIL_APP_ENGINE;
}

export function activeMobileMailExecution(engine: string | undefined | null, status: string) {
  return usesMailAppAccount(engine) && ['queued', 'claimed', 'sending', 'unknown'].includes(status);
}

// 人工核对后原始原因码仍在。仅展示当前有效结论，不能用手机版本或错误文字推断发送依据。
export function thunderbirdConfirmation(engine: string | undefined | null, status: string, reason?: string | null, manuallyResolved?: boolean) {
  if (engine !== THUNDERBIRD_ENGINE) return;
  if (status === 'submitted' && reason === 'thunderbird_submitted' && !manuallyResolved) {
    return { source: '写信窗口已关闭', detail: '手机助手已在 Thunderbird 中点击发送，写信窗口随后关闭，未检测到错误。' };
  }
  if (status !== 'sent') return;
  if (manuallyResolved) return { source: '人工核对', detail: '已按人工核对结果登记为已发送。' };
  if (reason === 'thunderbird_sent_folder_confirmed') {
    return { source: '自动核对「已发送」', detail: '手机助手已在 Thunderbird 当前账号的「已发送」文件夹中核对本次邮件的收件人、主题、正文和发送时间。' };
  }
  if (reason === 'thunderbird_sent_confirmed') {
    return { source: '应用提示', detail: '手机助手已收到 Thunderbird 的发送成功提示。' };
  }
}

export function mobileMailStatus(engine: string | undefined | null, status: string, reason?: string | null) {
  if (engine === THUNDERBIRD_ENGINE) {
    if (status === 'submitted') return '已提交发送';
    if (status === 'failed' && reason === 'thunderbird_send_failed') return '发送失败';
    if (status === 'unknown' && reason === 'thunderbird_compose_open') return '写信窗口未关闭 · 需要检查';
    if (status === 'unknown') return '发送结果待核对';
    if (status === 'needs_action' && reason === 'thunderbird_not_clicked') return '未点击发送';
  }
  if (engine !== GMAIL_PREFILL_ENGINE) return;
  if (status === 'sending') return '正在打开 Gmail';
  if (status === 'failed' && reason === 'gmail_draft_opened') return '已核对 · 未发出';
  if (gmailDraftOpened(engine, status, reason)) return '已交给 Gmail · 待核对';
}

export function canChooseMailPhone(phone: ExecutionPhone, hasBinding: boolean) {
  return phoneMailApp(phone) === 'thunderbird' || !hasBinding || !!phone.gmail?.address || supportsGmailPrefill(phone) || phone.capabilities?.protocol === 7;
}
function needsGmailUpgrade(phone: ExecutionPhone): boolean {
  const protocol = phone.capabilities?.protocol ?? 1;
  // 旧协议只能继续用已经核对过发件人的设备。
  return protocol < 4 || (protocol === 4 && !phone.gmail?.address);
}

export function phoneAccounts(phone: ExecutionPhone & { account?: string | null }) {
  if (phone.status === 'revoked') return [];
  const installed = phone.capabilities?.installed || [];
  const names: Record<string,string | null | undefined> = { whatsapp: phone.account, ...phone.capabilities?.accounts };
  return Object.entries(MOBILE_LABELS).flatMap(([platform, label]) => {
    if (isMobileMail(platform) && platform !== phoneMailApp(phone)) return [];
    if (platform === 'thunderbird') {
      const account = installed.includes(platform) ? '使用 App 当前账号' : '未安装';
      return [{ platform, label, account }];
    }
    if (platform === 'gmail' && gmailAutoSendUnsupported(phone)) return [{ platform, label, account: GMAIL_UNSUPPORTED }];
    // 新协议使用 App 当前账号，旧设备识别的发件地址不代表现在的 Gmail 账号。
    const name = platform === 'gmail' ? phone.gmail?.address : names[platform];
    if (!name && !installed.includes(platform)) return [];
    let account = name || '使用 App 当前账号';
    if (platform === 'gmail') {
      if (supportsGmailAppSend(phone)) account = installed.includes('gmail') ? '使用 App 当前账号' : '未安装';
      else if (supportsGmailPrefill(phone)) account = installed.includes('gmail') ? '在手机核对并发送' : '未安装';
      else if (needsGmailUpgrade(phone)) account = '请升级手机助手';
    }
    return [{ platform, label, account }];
  });
}

export function phoneUnavailableReason(phone: ExecutionPhone, platform?: string): string | undefined {
  if (phone.status === 'revoked') return '已解除绑定';
  if (isMobileMail(platform) && platform !== phoneMailApp(phone)) return '手机邮件应用已变更，请重新预览';
  if (platform === 'gmail' && gmailAutoSendUnsupported(phone)) return GMAIL_UNSUPPORTED;
  if (platform === 'gmail' && needsGmailUpgrade(phone)) return '请升级手机助手以使用 Gmail 当前登录账号';
  if (!phone.online) return '离线，请打开手机助手连接平台';
  if ((phone.capabilities?.protocol || 1) < 2 && platform !== 'whatsapp') return '请更新手机助手';
  if ((phone.capabilities?.protocol || 1) >= 2 && (!platform || !phone.capabilities?.installed?.includes(platform))) return `未安装 ${MOBILE_LABELS[platform || ''] || '对应应用'}`;
  if (phone.capabilities?.accessibility === false) return '请开启 Beacon 无障碍服务';
  if (phone.status !== 'ready') return '在线，待开启执行。请在手机任务页开始或继续工作';
  return undefined;
}

export function mailPreviewBlock(phone: ExecutionPhone | undefined, snapshot?: {engine?: string; channel?: string; protocol?: number}) {
  if (!phone || !snapshot) return '无法确认执行手机，请重新选择并预览';
  const platform = confirmedMailApp(snapshot.engine);
  if ((snapshot.channel && snapshot.channel !== platform) ||
      (snapshot.protocol && snapshot.protocol !== phone.capabilities?.protocol)) {
    return '手机邮件应用已变更，请重新预览';
  }
  return phoneUnavailableReason(phone, platform);
}

export function mobileQueueMessage(phone: ExecutionPhone | undefined, platform: string, engine?: string) {
  if (phone && isMobileMail(platform) && platform !== phoneMailApp(phone)) {
    return '手机邮件应用已变更，原确认不会转交另一应用。请先核对原任务。';
  }
  if (platform === 'gmail' && gmailAutoSendUnsupported(phone)) return GMAIL_UNSUPPORTED + '。' + GMAIL_UNSUPPORTED_DETAIL;
  const prefill = engine === GMAIL_PREFILL_ENGINE;
  if (phone && platform === 'gmail' && engine && supportsGmailAppSend(phone) && engine !== GMAIL_APP_ENGINE) {
    return '这封邮件由旧版手机助手确认，升级后不会自动发送。请核对原任务，重新预览后再确认。';
  }
  const unavailable = phone && phoneUnavailableReason(phone, platform);
  if (unavailable && platform === 'thunderbird') return unavailable;
  const status = unavailable || (phone?.capabilities?.unlocked === false ? '等待手机解锁' : '等待手机领取');
  if (prefill) return `${status}。本条为旧版预填任务，请在 Gmail 核对并手动发送。`;
  return `${status}。手机将自动执行并回填结果。`;
}

export function executionPhoneId(phones: ExecutionPhone[], platform?: string, previous?: string): string | undefined {
  const visible = phones.filter(phone => phone.status !== 'revoked');
  const hasBinding = visible.some(phone => phone.gmail?.address);
  const mail = isMobileMail(platform);
  const eligible = mail ? visible.filter(phone => canChooseMailPhone(phone, hasBinding)) : visible;
  if (previous && eligible.some(phone => phone.id === previous)) return previous;
  // 有新助手时，即使暂时离线或未装 Thunderbird，也不自动换用旧版 Gmail。
  const current = mail ? eligible.filter(phone => phoneMailApp(phone) === 'thunderbird') : [];
  const choices = current.length ? current : eligible;
  const ready = choices.filter(phone => !phoneUnavailableReason(phone, mail ? phoneMailApp(phone) : platform));
  if (ready.length === 1) return ready[0].id;
  return choices.length === 1 ? choices[0].id : undefined;
}

export function mobilePlatform(channel: string, contact?: string | null): string | undefined {
  if (channel === 'email') return 'thunderbird';
  if (channel !== 'other_social') return MOBILE_ACTIONS[channel] ? channel : undefined;
  try { const host = new URL(contact || '').hostname.toLowerCase().replace(/^(www|m)\./, ''); return host === 'youtube.com' ? 'youtube' : ['x.com', 'twitter.com'].includes(host) ? 'x' : undefined; } catch { return undefined; }
}

export function defaultExecutionMode(channel: string): string {
  return channel === 'email' || MOBILE_ACTIONS[channel] || channel === 'other_social' ? 'mobile' : 'manual';
}

export function pairingServer(value: string): string {
  const u = new URL(value.trim());
  const parts = u.hostname.split('.').map(Number);
  const ipv4 = parts.length === 4 && parts.every(v => Number.isInteger(v) && v >= 0 && v <= 255);
  const lan = ipv4 && (parts[0] === 10 || parts[0] === 192 && parts[1] === 168 || parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31);
  const usb = u.hostname === '127.0.0.1' && u.port === '8000';
  if (u.protocol !== 'https:' && !(u.protocol === 'http:' && (lan || usb))) throw new Error('云端使用 HTTPS；局域网填写电脑 IP，例如 http://192.168.1.100:8000');
  if (u.username || u.password || u.pathname !== '/' || u.search || u.hash) throw new Error('只填写服务器根地址');
  return u.origin;
}

export function phoneStatusLabel(phone: ExecutionPhone): string {
  if (phone.status === 'revoked') return '已解除';
  if (!phone.online) return '离线';
  if (phone.status === 'ready') return phone.capabilities?.unlocked === false ? '在线 · 等待解锁' : '在线 · 执行就绪';
  return '在线 · 执行已暂停';
}

export const resultHelp: Record<string, string> = {
  execution_error: '请查看执行记录，并在手机核实是否发出。',
  not_registered: '对方未注册，请选择其他联系方式；普通电话仍可保留。',
  messaging_unavailable: '对方未开放此联系入口，本次处理已完成，可按需换用其他渠道。',
  connection_required: '需要先建立连接，请在手机处理。',
  network_error: '检查手机网络后，可重新准备本次触达。',
  account_action_required: '请在手机处理登录或账号状态，再重新准备。',
  target_unverified: '未能确认目标聊天，可查看截图后人工处理。',
  entry_not_found: '暂未找到发送入口，可人工接管。',
  send_unconfirmed: '先核对实际聊天，确认结果前不要重复发送。',
};
export const canTakeOver = (status:string) => ["needs_action","failed","cancelled"].includes(status);
