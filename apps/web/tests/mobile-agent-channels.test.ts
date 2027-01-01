import { describe, expect, it } from 'vitest';
import {
  CHANNELS, PHONE_PROTOCOL, SOCIAL_CHANNELS, channelLabel, channelRows, gmailHistorySender, isGmailDraft, isSocialChannel, senderMatches, socialAccounts,
} from '../../mobile-agent/lib/channels';
import { gmailDraftReview, needsAttention, recoveryStep, type ExecutionHold } from '../../mobile-agent/lib/execution-hold';

const identity = { address: 'seller@work.example', revision: 'revision-1' };
const current = { channel: 'gmail', protocol: 5, sender: 'Gmail 当前登录账号', sender_mode: 'current_app' };
const draft = { ...current, protocol: 6, engine: 'gmail-compose-v3', action: 'send_email', sender_mode: 'manual_confirm' };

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

  it('新版手机只接收本人手动发送的 Gmail 预填任务，旧任务必须重新确认', () => {
    expect(PHONE_PROTOCOL).toBe(6);
    expect(isGmailDraft(draft)).toBe(true);
    expect(senderMatches(draft, '', {})).toBe(true);
    for (const unsupported of [
      current, { ...current, protocol: 4, sender: identity.address },
      { ...draft, protocol: 5 }, { ...draft, engine: 'gmail-compose-v2' },
      { ...draft, action: 'direct_message' }, { ...draft, sender_mode: 'current_app' }, { ...draft, sender_mode: undefined },
    ]) {
      expect(isGmailDraft(unsupported)).toBe(false);
      expect(senderMatches(unsupported, '', { gmail: identity.address })).toBe(false);
    }
  });

  it('交接给 Gmail 后仍待核对，允许继续领取社媒任务，网页核实后移出待核对', () => {
    const review: ExecutionHold = {
      id: 'draft', task_id: 'task', status: 'unknown', wait_seconds: 0, channel: 'gmail', reason_code: 'gmail_draft_opened',
    };
    const result = { id: review.id, phase: 'gmail_handoff', outcome: 'unknown', reported: true };
    expect(gmailDraftReview([review])).toBe(review);
    expect(gmailDraftReview([{ ...review, reason_code: 'send_unconfirmed' }])?.id).toBe(review.id);
    expect(gmailDraftReview([{ ...review, status: 'claimed' }])).toBeUndefined();
    expect(gmailDraftReview([{ ...review, channel: 'whatsapp' }])).toBeUndefined();
    expect(gmailDraftReview([])).toBeUndefined();
    expect(needsAttention(result, [review])).toBe(true);
    expect(recoveryStep(false, review)).toBeNull();
    expect(needsAttention(result, [])).toBe(false);
    expect(needsAttention({ ...result, reported: false }, [])).toBe(true);
  });

  it('记录使用任务实际核对的邮箱，不将账号占位文字当成发件人', () => {
    expect(gmailHistorySender(draft)).toBe('以 Gmail 实际发件账号为准');
    expect(gmailHistorySender(draft, identity.address)).toBe('以 Gmail 实际发件账号为准');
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
