import { expect, it } from 'vitest';
import { executionPhoneId, gmailPrefillStatus, phoneAccounts, phoneStatusLabel, mobilePlatform, MOBILE_ACTIONS, defaultExecutionMode, phoneUnavailableReason } from '../src/lib/mobile-channels';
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
  expect(mobilePlatform('email', 'mail@example.com')).toBe('gmail');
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
  expect(gmailPrefillStatus(engine, 'sending')).toBe('正在打开 Gmail');
  expect(gmailPrefillStatus(engine, 'unknown', reason)).toBe('已交给 Gmail · 待核对');
  expect(gmailPrefillStatus(engine, 'unknown', 'execution_error')).toBeUndefined();
  expect(gmailPrefillStatus(engine, 'unknown', null)).toBeUndefined();
  expect(gmailPrefillStatus('gmail-compose-v2', 'unknown', reason)).toBeUndefined();
  expect(gmailPrefillStatus(engine, 'failed', reason)).toBe('已核对 · 未发出');
  expect(gmailPrefillStatus(engine, 'failed', 'execution_error')).toBeUndefined();
  for (const status of ['sent','needs_action','cancelled']) {
    expect(gmailPrefillStatus(engine, status, reason)).toBeUndefined();
  }
});
