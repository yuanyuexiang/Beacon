import { expect, it } from 'vitest';
import { activeMobileMailExecution, canChooseMailPhone, confirmedMailApp, executionPhoneId, mailPreviewBlock, phoneMailApp, mobileMailStatus, mobileQueueMessage, thunderbirdConfirmation, supportsGmailAppSend, supportsGmailPrefill, phoneAccounts, phoneStatusLabel, mobilePlatform, MOBILE_ACTIONS, defaultExecutionMode, phoneUnavailableReason } from '../src/lib/mobile-channels';
it('explains connected but paused phones without requiring a recorded Facebook name', () => {
  const phone = {id:'phone',label:'Xiaomi',online:true,status:'paired',capabilities:{protocol:2,installed:['facebook'],accessibility:true}};
  expect(phoneUnavailableReason(phone,'facebook')).toContain('待开启执行');
  expect(phoneUnavailableReason({...phone,status:'ready'},'facebook')).toBeUndefined();
  expect(phoneUnavailableReason({...phone,status:'ready',online:false},'facebook')).toContain('离线');
  expect(phoneUnavailableReason(phone,'tiktok')).toContain('未安装 TikTok');
  expect(phoneUnavailableReason({...phone,status:'ready',capabilities:{...phone.capabilities,installed:['whatsapp']}},'whatsapp')).toBeUndefined();
});
it('shows actual platform names and never treats arbitrary links as phone channels', () => {
  expect(mobilePlatform('other_social', 'https://www.youtube.com/@shop')).toBe('youtube');
  expect(mobilePlatform('other_social', 'https://x.com/shop')).toBe('x');
  expect(mobilePlatform('other_social', 'https://youtube.com.evil.test/shop')).toBeUndefined();
  expect(mobilePlatform('email', 'mail@example.com')).toBe('thunderbird');
});
it('exposes explicit requests without a hidden public-comment fallback', () => {
  expect(MOBILE_ACTIONS.linkedin.map(a => a.value)).toContain('inmail');
  expect(MOBILE_ACTIONS.youtube[0].value).toBe('contact_discovery');
  expect(Object.values(MOBILE_ACTIONS).flat().some(a => a.value === 'comment')).toBe(false);
});

it('defaults email and social preparation to phones, never to the shared Gmail service', () => {
  for (const channel of ['email', 'facebook', 'instagram', 'whatsapp', 'linkedin', 'tiktok', 'other_social']) expect(defaultExecutionMode(channel)).toBe('mobile');
  expect(defaultExecutionMode('phone')).toBe('manual');
  expect(defaultExecutionMode('contact_form')).toBe('manual');
});

it('keeps a locked phone online and accepts queued work without claiming readiness to send now', () => {
  const phone = {id:'phone',label:'Xiaomi',online:true,status:'ready',capabilities:{protocol:2,installed:['facebook'],accessibility:true,unlocked:false}};
  expect(phoneStatusLabel(phone)).toBe('在线 · 等待解锁');
  expect(phoneUnavailableReason(phone,'facebook')).toBeUndefined();
  expect(phoneStatusLabel({...phone,status:'paired'})).toBe('在线 · 执行已暂停');
  expect(phoneStatusLabel({...phone,online:false})).toBe('离线');
});

it('keeps verified protocol 4 mailboxes and directs other older phones to upgrade', () => {
  const d = {id:'mine', label:'Phone', online:true, status:'ready', capabilities:{protocol:4, installed:['gmail'], accessibility:true}};
  expect(MOBILE_ACTIONS.gmail.map(a => a.value)).toEqual(['send_email']);
  expect(phoneUnavailableReason(d, 'gmail')).toContain('升级');
  expect(phoneAccounts(d)[0].account).toContain('升级');
  const verified = {...d,gmail:{address:'sales@example.org',revision:'rev'}};
  expect(phoneAccounts(verified)[0].account).toBe('sales@example.org');
  expect(phoneUnavailableReason(verified, 'gmail')).toBeUndefined();
  expect(phoneUnavailableReason({...verified, capabilities:{...d.capabilities,protocol:3}}, 'gmail')).toContain('升级');
  expect(phoneUnavailableReason({...verified, capabilities:{...d.capabilities,installed:[]}}, 'gmail')).toContain('未安装');
  expect(phoneUnavailableReason({...verified,online:false}, 'gmail')).toContain('离线');
});

it('uses Gmail on a ready phone without a manually configured sender', () => {
  const phone = {id:'mine', label:'Phone', online:true, status:'ready',
    capabilities:{protocol:5, installed:['gmail', 'facebook', 'instagram'], accessibility:true}};
  expect(phoneUnavailableReason(phone, 'gmail')).toBeUndefined();
  expect(phoneUnavailableReason({...phone, status:'paired'}, 'gmail')).toContain('待开启执行');
  expect(phoneUnavailableReason({...phone, status:'revoked'}, 'gmail')).toContain('已解除');
  expect(phoneUnavailableReason({...phone, online:false}, 'gmail')).toContain('离线');
  expect(phoneUnavailableReason({...phone, capabilities:{...phone.capabilities, installed:[]}}, 'gmail')).toContain('未安装');
  expect(phoneUnavailableReason({...phone, capabilities:{...phone.capabilities, accessibility:false}}, 'gmail')).toContain('无障碍');
  expect(phoneAccounts(phone).map(item => item.account)).toEqual(Array(3).fill('使用 App 当前账号'));
});

it('shows only the checked Gmail sender and keeps the other app labels independent', () => {
  const phone = {id:'mine', label:'Phone', status:'ready', account:'+441234567890',
    capabilities:{protocol:5, installed:['gmail','facebook','whatsapp'], accounts:{gmail:'unverified',facebook:'Company'}}};
  const accounts = phoneAccounts(phone);
  expect(accounts).toHaveLength(3);
  expect(accounts.find(item => item.platform === 'gmail')?.account).toBe('使用 App 当前账号');
  expect(accounts.find(item => item.platform === 'facebook')?.account).toBe('Company');
  expect(accounts.find(item => item.platform === 'whatsapp')?.account).toBe(phone.account);
  expect(phoneAccounts({...phone,status:'revoked'})).toEqual([]);
  const checked = phoneAccounts({...phone,gmail:{address:'alice@example.org',revision:'r1'}});
  expect(checked.find(item => item.platform === 'gmail')?.account).toBe('alice@example.org');
});

it('retains an explicit phone choice and never switches to another sender when the previous phone is offline', () => {
  const first = {id:'first', label:'First', online:true, status:'ready', capabilities:{protocol:5, installed:['gmail','instagram']}};
  const second = {...first, id:'second'};
  const checked = {address:'alice@example.org',revision:'r1'};
  expect(executionPhoneId([first], 'gmail')).toBe(first.id);
  expect(executionPhoneId([first, second], 'gmail')).toBeUndefined();
  expect(executionPhoneId([{...first,gmail:checked}, {...second,gmail:checked}], 'gmail', second.id)).toBe(second.id);
  expect(executionPhoneId([{...first,gmail:checked,online:false}, second], 'gmail')).toBe(first.id);
  expect(executionPhoneId([{...first,gmail:checked,online:false}, second], 'instagram')).toBe(second.id);
  expect(executionPhoneId([{...first,status:'revoked'}, second], 'gmail')).toBe(second.id);
});

it('lets a protocol 6 phone prefill Gmail even if a legacy mailbox belongs to another phone', () => {
  const phone = {id:'new', label:'Phone', online:true, status:'ready',
    capabilities:{protocol:6, installed:['gmail'], accessibility:true}};
  const legacy = {...phone, id:'old', online:false, gmail:{address:'legacy@example.org',revision:'rev'},
    capabilities:{...phone.capabilities, protocol:5}};
  expect(executionPhoneId([legacy, phone], 'gmail')).toBe('new');
  expect(executionPhoneId([legacy, phone], 'gmail', 'new')).toBe('new');
  expect(phoneAccounts({...phone, gmail:legacy.gmail})).toEqual([
    {platform:'gmail',label:'Gmail',account:'在手机核对并发送'},
  ]);
  expect(phoneUnavailableReason({...phone, capabilities:{...phone.capabilities, accessibility:false}}, 'gmail')).toContain('无障碍');
  expect(phoneUnavailableReason({...phone, capabilities:{...phone.capabilities, installed:[]}}, 'gmail')).toContain('未安装');
});

it('only shows an opened draft for an acknowledged handoff awaiting review', () => {
  const engine = 'gmail-compose-v3';
  const reason = 'gmail_draft_opened';
  expect(mobileMailStatus(engine, 'sending')).toBe('正在打开 Gmail');
  expect(mobileMailStatus(engine, 'unknown', reason)).toBe('已交给 Gmail · 待核对');
  expect(mobileMailStatus(engine, 'unknown', 'execution_error')).toBeUndefined();
  expect(mobileMailStatus(engine, 'unknown', null)).toBeUndefined();
  expect(mobileMailStatus('gmail-compose-v2', 'unknown', reason)).toBeUndefined();
  expect(mobileMailStatus(engine, 'failed', reason)).toBe('已核对 · 未发出');
  expect(mobileMailStatus(engine, 'failed', 'execution_error')).toBeUndefined();
  for (const status of ['sent','needs_action','cancelled']) {
    expect(mobileMailStatus(engine, status, reason)).toBeUndefined();
  }
});

it('uses the current Gmail app account on protocol 7 without applying a former sender binding', () => {
  const phone = {id:'new', label:'New phone', online:true, status:'ready',
    capabilities:{protocol:7, installed:['gmail','facebook'], accessibility:true, accounts:{gmail:'untrusted'}}};
  const old = {...phone, id:'old', online:false, gmail:{address:'old@example.org',revision:'previous'},
    capabilities:{...phone.capabilities,protocol:5}};
  expect(executionPhoneId([old,phone], 'gmail')).toBe('new');
  expect(supportsGmailAppSend(phone)).toBe(true);
  expect(supportsGmailPrefill(phone)).toBe(false);
  expect(phoneAccounts({...phone,gmail:old.gmail})).toEqual([
    {platform:'gmail',label:'Gmail',account:'使用 App 当前账号'},
    {platform:'facebook',label:'Facebook',account:'使用 App 当前账号'},
  ]);
  expect(phoneUnavailableReason({...phone,capabilities:{...phone.capabilities,accessibility:false}},'gmail')).toContain('无障碍');
  expect(activeMobileMailExecution('gmail-app-v4','unknown')).toBe(true);
  expect(activeMobileMailExecution('gmail-app-v4','sent')).toBe(false);
  expect(mobileMailStatus('gmail-app-v4','unknown','gmail_draft_opened')).toBeUndefined();
});

it('describes queued work according to the target device and confirmed task version', () => {
  const phone = {id:'mine', label:'My phone', online:true, status:'ready',
    capabilities:{protocol:7, installed:['gmail','instagram'], accessibility:true}};
  const engine = 'gmail-app-v4';
  const queued = mobileQueueMessage(phone,'gmail',engine);
  expect(queued).toEqual(mobileQueueMessage(phone,'instagram'));
  expect(queued).toContain('自动执行');
  expect(queued).not.toMatch(/开启|手动|预填/);
  expect(mobileQueueMessage({...phone,online:false},'gmail',engine)).toContain('离线');
  expect(mobileQueueMessage({...phone,status:'paired'},'gmail',engine)).toContain('待开启执行');
  expect(mobileQueueMessage({...phone,capabilities:{...phone.capabilities,unlocked:false}},'gmail',engine)).toContain('等待手机解锁');
  const oldPhone = {...phone,capabilities:{...phone.capabilities,protocol:6}};
  expect(mobileQueueMessage(oldPhone,'gmail','gmail-compose-v3')).toContain('手动发送');
  expect(mobileQueueMessage(phone,'gmail','gmail-compose-v3')).toContain('升级后不会自动发送');
});

it('disables only Gmail on an explicitly unsupported phone without silently switching a selection', () => {
  const phone = {id:'mine',label:'Xiaomi',online:true,status:'ready',capabilities:{protocol:7,installed:['gmail','instagram'],gmail_auto_send:false}};
  const other = {...phone,id:'other',capabilities:{...phone.capabilities,gmail_auto_send:true}};
  const message = '这台手机不支持 Gmail 自动发送';
  expect(phoneUnavailableReason(phone,'gmail')).toBe(message);
  expect(phoneUnavailableReason({...phone,status:'paired',online:false},'gmail')).toBe(message);
  expect(phoneUnavailableReason(phone,'instagram')).toBeUndefined();
  expect(phoneAccounts(phone)).toEqual([
    {platform:'gmail',label:'Gmail',account:message},
    {platform:'instagram',label:'Instagram',account:'使用 App 当前账号'},
  ]);
  expect(mobileQueueMessage(phone,'gmail','gmail-app-v4')).toContain(message);
  expect(mobileQueueMessage(phone,'gmail','gmail-app-v4')).not.toContain('手机将自动执行');
  expect(supportsGmailAppSend(phone)).toBe(false);
  expect(supportsGmailAppSend(other)).toBe(true);
  expect(executionPhoneId([phone,other],'gmail','mine')).toBe('mine');
  expect(executionPhoneId([phone,other],'gmail')).toBe('other');
  expect(executionPhoneId([phone],'gmail')).toBe('mine');
  const downgraded = {...phone,capabilities:{...phone.capabilities,protocol:6}};
  expect(phoneUnavailableReason(downgraded,'gmail')).toBeUndefined();
  expect(phoneAccounts(downgraded)[0].account).toBe('在手机核对并发送');
  expect(mobileQueueMessage(downgraded,'gmail','gmail-compose-v3')).toContain('请在 Gmail 核对并手动发送');
});

const thunderbirdPhone = {
  id:'current', label:'Phone', online:true, status:'ready',
  capabilities:{protocol:8, installed:['thunderbird','instagram','gmail'], gmail_auto_send:false, accessibility:true},
};
const thunderbirdMail = { protocol:8, channel:'thunderbird', engine:'thunderbird-app-v1' };

it('uses Thunderbird with no separate registration, even with legacy Gmail data on the device', () => {
  const phone = {...thunderbirdPhone, gmail:{address:'old@example.org',revision:'legacy'}};
  expect(phoneMailApp(phone)).toBe('thunderbird');
  expect(canChooseMailPhone(thunderbirdPhone, true)).toBe(true);
  expect(phoneAccounts(phone)).toEqual([
    {platform:'thunderbird',label:'Thunderbird',account:'使用 App 当前账号'},
    {platform:'instagram',label:'Instagram',account:'使用 App 当前账号'},
  ]);
  expect(MOBILE_ACTIONS.thunderbird).toEqual([{value:'send_email',label:'发送邮件'}]);
  expect(phoneUnavailableReason(phone, 'thunderbird')).toBeUndefined();
  expect(mobileQueueMessage(phone,'thunderbird',thunderbirdMail.engine)).toBe(mobileQueueMessage(phone,'instagram'));
});

it('never falls back from Thunderbird to a ready legacy Gmail device or accepts a stale preview', () => {
  const legacy = {...thunderbirdPhone,id:'legacy',capabilities:{protocol:7, installed:['gmail']}};
  const missing = {...thunderbirdPhone, capabilities:{...thunderbirdPhone.capabilities, installed:['gmail','instagram']}};
  expect(phoneAccounts(missing)[0].account).toBe('未安装');
  expect(executionPhoneId([legacy,missing], 'thunderbird')).toBe(missing.id);
  expect(executionPhoneId([legacy,missing], 'thunderbird',legacy.id)).toBe(legacy.id);
  expect(phoneUnavailableReason(missing,'thunderbird')).toBe('未安装 Thunderbird');
  expect(phoneUnavailableReason(missing,'instagram')).toBeUndefined();
  expect(mailPreviewBlock(thunderbirdPhone,thunderbirdMail)).toBeUndefined();
  expect(mailPreviewBlock(missing,thunderbirdMail)).toBe('未安装 Thunderbird');
  expect(mailPreviewBlock(legacy,thunderbirdMail)).toContain('重新预览');
  expect(mailPreviewBlock(thunderbirdPhone,{engine:'gmail-app-v4'})).toContain('重新预览');
  expect(mobileQueueMessage(thunderbirdPhone,'gmail','gmail-app-v4')).toContain('不会转交');
  expect(mobileQueueMessage(legacy,'thunderbird',thunderbirdMail.engine)).toContain('不会转交');
});

it('separates Thunderbird receipts from Gmail handoffs and preserves the original app in history', () => {
  expect(confirmedMailApp(thunderbirdMail.engine)).toBe('thunderbird');
  for (const engine of [undefined, 'gmail-compose-v3', 'gmail-app-v4']) expect(confirmedMailApp(engine)).toBe('gmail');
  expect(mobileMailStatus(thunderbirdMail.engine,'needs_action','thunderbird_not_clicked')).toBe('未点击发送');
  expect(mobileMailStatus(thunderbirdMail.engine,'unknown','send_unconfirmed')).toBe('发送结果待核对');
  expect(mobileMailStatus(thunderbirdMail.engine,'unknown','gmail_draft_opened')).toBe('发送结果待核对');
  expect(activeMobileMailExecution(thunderbirdMail.engine,'unknown')).toBe(true);
  expect(activeMobileMailExecution(thunderbirdMail.engine,'sent')).toBe(false);
});

it('distinguishes Thunderbird success prompts, sent-folder matches and manual outcomes', () => {
  const {engine} = thunderbirdMail;
  const folder = 'thunderbird_sent_folder_confirmed';
  expect(thunderbirdConfirmation(engine, 'sent', 'thunderbird_sent_confirmed')?.source).toBe('应用提示');
  expect(thunderbirdConfirmation(engine, 'sent', folder, false)?.source).toBe('自动核对「已发送」');
  expect(thunderbirdConfirmation(engine, 'sent', folder, false)?.detail).toContain('收件人、主题、正文和发送时间');
  expect(thunderbirdConfirmation(engine, 'sent', 'send_unconfirmed', true)?.source).toBe('人工核对');
  expect(thunderbirdConfirmation(engine, 'sent', folder, true)?.source).toBe('人工核对');
  expect(thunderbirdConfirmation(engine, 'sent')).toBeUndefined();
  expect(thunderbirdConfirmation(engine, 'sent', 'send_unconfirmed')).toBeUndefined();
  expect(thunderbirdConfirmation(engine, 'unknown', folder)).toBeUndefined();
  expect(thunderbirdConfirmation(engine, 'failed', folder, true)).toBeUndefined();
  expect(thunderbirdConfirmation('gmail-app-v4', 'sent', folder)).toBeUndefined();
});

it('distinguishes Thunderbird submission from sent and interrupted outcomes', () => {
  const {engine} = thunderbirdMail;
  const reason = 'thunderbird_submitted';
  expect(mobileMailStatus(engine, 'submitted', reason)).toBe('已提交发送');
  expect(thunderbirdConfirmation(engine, 'submitted', reason)?.detail).toContain('点击发送');
  expect(activeMobileMailExecution(engine, 'submitted')).toBe(false);
  expect(thunderbirdConfirmation(engine, 'submitted', 'thunderbird_sent_confirmed')).toBeUndefined();
  expect(thunderbirdConfirmation(engine, 'submitted', reason, true)).toBeUndefined();
  expect(thunderbirdConfirmation('gmail-app-v4', 'submitted', reason)).toBeUndefined();
  for (const status of ['unknown', 'failed', 'sending', 'sent']) {
    expect(thunderbirdConfirmation(engine, status, reason)).toBeUndefined();
  }
  expect(mobileMailStatus(engine, 'unknown', 'thunderbird_compose_open')).toContain('需要检查');
  expect(mobileMailStatus(engine, 'unknown', 'thunderbird_interrupted')).toBe('发送结果待核对');
  expect(mobileMailStatus(engine, 'failed', 'thunderbird_send_failed')).toBe('发送失败');
  expect(mobileMailStatus(engine, 'sent', 'thunderbird_compose_open')).toBeUndefined();
});
