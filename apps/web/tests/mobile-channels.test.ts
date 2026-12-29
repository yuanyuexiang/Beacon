import { expect, it } from 'vitest';
import { phoneStatusLabel, mobilePlatform, MOBILE_ACTIONS, defaultExecutionMode, phoneUnavailableReason } from '../src/lib/mobile-channels';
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

it('defaults social preparation to phones while email retains Gmail', () => {
  for (const channel of ['facebook', 'instagram', 'whatsapp', 'linkedin', 'tiktok', 'other_social']) expect(defaultExecutionMode(channel)).toBe('mobile');
  expect(defaultExecutionMode('email')).toBe('gmail');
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

it('uses only a verified Gmail phone for personal email, independent of social accounts', () => {
  const d = {id:'mine', label:'Phone', online:true, status:'ready', capabilities:{protocol:4, installed:['gmail'], accessibility:true}};
  expect(defaultExecutionMode('email', true)).toBe('mobile');
  expect(MOBILE_ACTIONS.gmail.map(a => a.value)).toEqual(['send_email']);
  expect(phoneUnavailableReason(d, 'gmail')).toContain('绑定');
  const verified = {...d,gmail:{address:'sales@example.org',revision:'rev'}};
  expect(phoneUnavailableReason(verified, 'gmail')).toBeUndefined();
  expect(phoneUnavailableReason({...verified, capabilities:{...d.capabilities,protocol:3}}, 'gmail')).toContain('升级');
  expect(phoneUnavailableReason({...verified, capabilities:{...d.capabilities,installed:[]}}, 'gmail')).toContain('未安装');
  expect(phoneUnavailableReason({...verified,online:false}, 'gmail')).toContain('离线');
});
