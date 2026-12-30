import { describe, expect, it } from 'vitest';
import {
  CHANNELS, SOCIAL_CHANNELS, channelLabel, channelRows, gmailHistorySender, isSocialChannel, senderMatches, socialAccounts,
} from '../../mobile-agent/lib/channels';

const identity = { address: 'seller@work.example', revision: 'revision-1' };
const current = { channel: 'gmail', protocol: 5, sender: 'Gmail 当前登录账号', sender_mode: 'current_app' };

describe('手机助手渠道账号', () => {
  it('Gmail 与其他已安装 App 同列，未登记发件人也能直接看到', () => {
    const installed = ['whatsapp', 'facebook', 'instagram', 'gmail', 'linkedin'];
    const rows = channelRows(installed, '', {});
    expect(rows.map(row => row.id)).toEqual(installed);
    expect(rows.every(row => row.installed && row.caption === '使用 App 当前账号')).toBe(true);
    expect(channelLabel('gmail')).toBe('Gmail');
    expect(channelRows(['gmail'], '', {})).toEqual([rows[3]]);
    expect(CHANNELS.filter(c => c.id === 'gmail')).toHaveLength(1);
  });

  it('设备概览不显示地址，卸载 Gmail 后仍可管理上次识别的邮箱', () => {
    const accounts = { gmail: 'ignored@work.example', facebook: 'cafe' };
    expect(channelRows([], '', accounts, identity)).toEqual([
      { id: 'facebook', label: 'Facebook / Messenger', installed: false, caption: 'cafe' },
      { id: 'gmail', label: 'Gmail', installed: false, caption: '使用 App 当前账号' },
    ]);
    expect(channelRows([], '', { gmail: identity.address })).toEqual([]);
  });

  it('邮件不进入社媒账号识别、通知或账号备注', () => {
    expect(SOCIAL_CHANNELS.map(c => c.id)).toEqual(['whatsapp', 'facebook', 'instagram', 'linkedin', 'tiktok', 'youtube', 'x']);
    expect(isSocialChannel('gmail')).toBe(false);
    expect(socialAccounts({ gmail: identity.address, whatsapp: '+44123456789', instagram: '   ', x: 'user' }))
      .toEqual({ whatsapp: '+44123456789', x: 'user' });
  });

  it('协议 5 将 Gmail 当前发件人交给手机原生核对，协议 4 仍需原邮箱', () => {
    expect(senderMatches(current, '', {})).toBe(true);
    expect(senderMatches({ ...current, sender: identity.address }, '', {}, identity)).toBe(true);
    expect(senderMatches({ ...current, sender_mode: undefined }, '', {}, identity)).toBe(false);
    expect(senderMatches({ ...current, protocol: 3 }, '', {})).toBe(false);
    const legacy = { channel: 'gmail', protocol: 4, sender: identity.address };
    expect(senderMatches(legacy, '', {}, identity)).toBe(true);
    expect(senderMatches(legacy, '', { gmail: identity.address })).toBe(false);
    expect(senderMatches(legacy, '', {}, { ...identity, address: 'other@work.example' })).toBe(false);
  });

  it('记录使用任务实际核对的邮箱，不将账号占位文字当成发件人', () => {
    expect(gmailHistorySender(current, identity.address)).toBe(identity.address);
    expect(gmailHistorySender(current)).toBe('未核对');
    expect(gmailHistorySender({ channel: 'gmail', protocol: 4, sender: identity.address })).toBe(identity.address);
  });

  it('已有社媒任务继续支持当前账号与指定账号', () => {
    expect(senderMatches({ channel: 'facebook', sender_mode: 'current_app', sender: 'Facebook 当前登录账号' }, '', {})).toBe(true);
    expect(senderMatches({ channel: 'instagram', sender: 'seller' }, '', { instagram: 'other' })).toBe(false);
    expect(senderMatches({ sender: '+44123456789' }, '+44123456789', {})).toBe(true);
  });
});
