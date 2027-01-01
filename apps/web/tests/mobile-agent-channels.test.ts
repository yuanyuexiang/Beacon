import { describe, expect, it } from 'vitest';
import {
  CHANNELS, GMAIL_UNSUPPORTED_REASON, PHONE_PROTOCOL, SOCIAL_CHANNELS, channelLabel, channelRows, gmailDeviceState, gmailHistorySender, isGmailAppSend, isLegacyGmailDraft, isSocialChannel, senderMatches, socialAccounts,
} from '../../mobile-agent/lib/channels';
import { gmailReview, needsAttention, recoveryStep, type ExecutionHold } from '../../mobile-agent/lib/execution-hold';

const identity = { address: 'seller@work.example', revision: 'revision-1' };
const current = { channel: 'gmail', protocol: 5, sender: 'Gmail 当前登录账号', sender_mode: 'current_app' };
const draft = { ...current, protocol: 6, engine: 'gmail-compose-v3', action: 'send_email', sender_mode: 'manual_confirm' };
const automatic = { ...current, protocol: 7, engine: 'gmail-app-v4', action: 'send_email' };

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

  it('设备明确不支持 Gmail 时提示系统保护写信页，其他渠道保持原样', () => {
    const state = gmailDeviceState({ gmail_auto_send: false, gmail: identity });
    const apps = ['whatsapp', 'gmail', 'instagram'];
    const rows = channelRows(apps, '', {}, state.identity, state.autoSend);
    const gmail = rows.find(row => row.id === 'gmail');
    expect(gmail).toEqual({ id: 'gmail', label: 'Gmail', installed: true, caption: '这台手机不支持 Gmail 自动发送' });
    expect(GMAIL_UNSUPPORTED_REASON).toBe('系统保护写信页，助手无法核对收件人和内容。');
    expect(rows.filter(row => row.id !== 'gmail')).toEqual(channelRows(['whatsapp', 'instagram'], '', {}));
    expect(channelRows([], '', {}, undefined, state.autoSend)).toEqual([{ ...gmail, installed: false }]);
  });

  it('解除配对、换机或服务器不再返回限制时清除原设备提示', () => {
    expect(gmailDeviceState({ gmail_auto_send: false }).autoSend).toBe(false);
    for (const state of [gmailDeviceState(), gmailDeviceState({}), gmailDeviceState({ gmail: null, gmail_auto_send: true })]) {
      expect(state).toEqual({ identity: undefined, autoSend: true });
      expect(channelRows(['gmail'], '', {}, state.identity, state.autoSend)[0].caption).toBe('使用 App 当前账号');
    }
  });

  it('邮件不进入社媒账号识别、通知或账号备注', () => {
    expect(SOCIAL_CHANNELS.map(c => c.id)).toEqual(['whatsapp', 'facebook', 'instagram', 'linkedin', 'tiktok', 'youtube', 'x']);
    expect(isSocialChannel('gmail')).toBe(false);
    expect(socialAccounts({ gmail: identity.address, whatsapp: '+44123456789', instagram: '   ', x: 'user' }))
      .toEqual({ whatsapp: '+44123456789', x: 'user' });
  });

  it('只执行协议 7 已确认的 Gmail 自动发送，不要求邮箱绑定，旧任务必须重新确认', () => {
    expect(PHONE_PROTOCOL).toBe(7);
    expect(isGmailAppSend(automatic)).toBe(true);
    expect(isLegacyGmailDraft(automatic)).toBe(false);
    expect(senderMatches(automatic, '', {})).toBe(true);
    expect(senderMatches(automatic, '', { gmail: identity.address })).toBe(true);
    for (const unsupported of [
      draft, current, { ...current, protocol: 4, sender: identity.address },
      { ...automatic, protocol: 6 }, { ...automatic, engine: 'gmail-compose-v3' },
      { ...automatic, action: 'direct_message' }, { ...automatic, sender_mode: 'manual_confirm' }, { ...automatic, sender_mode: undefined },
    ]) {
      expect(isGmailAppSend(unsupported)).toBe(false);
      expect(senderMatches(unsupported, '', { gmail: identity.address })).toBe(false);
    }
  });

  it('协议 7 的异常结果只提示核对，不当作旧版已打开草稿，也不要求暂停工作', () => {
    const review: ExecutionHold = {
      id: 'auto', task_id: 'task', status: 'unknown', wait_seconds: 145, channel: 'gmail', engine: automatic.engine, reason_code: 'send_unconfirmed',
    };
    const result = { id: review.id, phase: 'click_attempted', outcome: 'unknown', reported: true };
    expect(gmailReview([review])).toBe(review);
    expect(needsAttention(result, [review])).toBe(true);
    expect(recoveryStep(false, review)).toBeNull();
    expect(needsAttention(result, [])).toBe(false);
    expect(needsAttention({ ...result, outcome: 'sent' }, [])).toBe(false);
  });

  it('旧版预填邮件保留待核对状态，不阻止新任务，也不改变核对顺序', () => {
    expect(isLegacyGmailDraft(draft)).toBe(true);
    const review: ExecutionHold = {
      id: 'draft', task_id: 'task', status: 'unknown', wait_seconds: 0, channel: 'gmail', reason_code: 'gmail_draft_opened',
    };
    const result = { id: review.id, phase: 'gmail_handoff', outcome: 'unknown', reported: true };
    const lost = { ...review, engine: draft.engine, reason_code: 'send_unconfirmed' };
    const newer = { ...lost, id: 'auto', engine: automatic.engine };
    expect(gmailReview([review])).toBe(review);
    expect(gmailReview([newer, lost])).toBe(newer);
    expect(gmailReview([lost, newer])).toBe(lost);
    expect(recoveryStep(false, lost)).toBeNull();
    expect(gmailReview([{ ...review, status: 'claimed' }])).toBeUndefined();
    expect(gmailReview([{ ...review, channel: 'whatsapp' }])).toBeUndefined();
    expect(gmailReview([])).toBeUndefined();
    expect(needsAttention(result, [review])).toBe(true);
    expect(recoveryStep(false, review)).toBeNull();
    expect(needsAttention(result, [])).toBe(false);
    expect(needsAttention({ ...result, reported: false }, [])).toBe(true);
  });

  it('自动发送使用 Gmail 当前账号，历史邮件保留原有的发件人信息', () => {
    expect(gmailHistorySender(automatic)).toBe('Gmail 当前登录账号');
    expect(gmailHistorySender(automatic, identity.address)).toBe('Gmail 当前登录账号');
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
