import { describe, expect, it } from 'vitest';
import {
  CHANNELS, PHONE_PROTOCOL, SOCIAL_CHANNELS, channelLabel, channelRows, isLegacyGmailDraft,
  isMailChannel, isSocialChannel, isThunderbirdSend, mailHistorySender, senderMatches, socialAccounts,
} from '../../mobile-agent/lib/channels';
import {
  completedLocally, executionLabel, mailReview, needsAttention, recoveryStep, type ExecutionHold,
} from '../../mobile-agent/lib/execution-hold';

const identity = { address: 'seller@work.example' };
const current = { channel: 'gmail', protocol: 5, sender: 'Gmail 当前登录账号', sender_mode: 'current_app' };
const draft = { ...current, protocol: 6, engine: 'gmail-compose-v3', action: 'send_email', sender_mode: 'manual_confirm' };
const automatic = { ...current, protocol: 7, engine: 'gmail-app-v4', action: 'send_email' };
const thunderbird = {
  channel: 'thunderbird', protocol: 8, engine: 'thunderbird-app-v1', action: 'send_email',
  sender_mode: 'current_app', sender: 'Thunderbird 当前账号',
};

describe('手机助手渠道账号', () => {
  it('Thunderbird 与其他已安装 App 同列，无需绑定，Gmail 只显示在历史中', () => {
    const installed = ['whatsapp', 'facebook', 'instagram', 'thunderbird', 'linkedin'];
    const rows = channelRows([...installed, 'gmail'], '', {});
    expect(rows.map(row => row.id)).toEqual(installed);
    expect(rows.every(row => row.installed && row.caption === '使用 App 当前账号')).toBe(true);
    expect(channelLabel('thunderbird')).toBe('Thunderbird');
    expect(channelLabel('gmail')).toBe('Gmail');
    expect(channelRows(['thunderbird'], '', {})).toEqual([rows[3]]);
    expect(CHANNELS.filter(c => c.id === 'thunderbird')).toHaveLength(1);
    expect(CHANNELS.some(c => c.id === 'gmail')).toBe(false);
  });

  it('安装状态只取已安装列表，历史邮箱不能激活新渠道或显示为本方账号', () => {
    const accounts = { gmail: identity.address, thunderbird: identity.address, facebook: 'cafe' };
    expect(channelRows(['gmail'], '', accounts)).toEqual([
      { id: 'facebook', label: 'Facebook / Messenger', installed: false, caption: 'cafe' },
    ]);
    expect(channelRows(['thunderbird'], '', accounts).find(row => row.id === 'thunderbird')).toEqual({
      id: 'thunderbird', label: 'Thunderbird', installed: true, caption: '使用 App 当前账号',
    });
  });

  it('两种邮件应用都不进入社媒账号识别、通知或账号备注', () => {
    expect(SOCIAL_CHANNELS.map(c => c.id)).toEqual(['whatsapp', 'facebook', 'instagram', 'linkedin', 'tiktok', 'youtube', 'x']);
    for (const mail of ['gmail', 'thunderbird']) {
      expect(isMailChannel(mail)).toBe(true);
      expect(isSocialChannel(mail)).toBe(false);
    }
    expect(socialAccounts({ gmail: identity.address, thunderbird: identity.address, whatsapp: '+44123456789', instagram: '   ', x: 'user' }))
      .toEqual({ whatsapp: '+44123456789', x: 'user' });
  });

  it('只接受协议 8 的 Thunderbird 当前账号快照，其他渠道不能冒用邮件动作', () => {
    expect(PHONE_PROTOCOL).toBe(8);
    expect(isThunderbirdSend(thunderbird)).toBe(true);
    expect(isLegacyGmailDraft(thunderbird)).toBe(false);
    expect(senderMatches(thunderbird, '', {})).toBe(true);
    expect(senderMatches(thunderbird, '', { gmail: identity.address })).toBe(true);
    for (const unsupported of [
      automatic, draft, current, { ...current, protocol: 4, sender: identity.address },
      { ...thunderbird, channel: 'gmail' }, { ...thunderbird, channel: 'instagram' },
      { ...thunderbird, protocol: 7 }, { ...thunderbird, engine: automatic.engine },
      { ...thunderbird, action: 'direct_message' }, { ...thunderbird, sender: identity.address },
      { ...thunderbird, sender_mode: 'manual_confirm' }, { ...thunderbird, sender_mode: undefined },
    ]) {
      expect(isThunderbirdSend(unsupported)).toBe(false);
      expect(senderMatches(unsupported, '', { gmail: identity.address, thunderbird: identity.address })).toBe(false);
    }
  });

  it.each([automatic, thunderbird])('$channel 结果未知时提醒核对，不要求暂停工作', snapshot => {
    const review: ExecutionHold = {
      id: 'auto', task_id: 'task', status: 'unknown', wait_seconds: 145, channel: snapshot.channel,
      engine: snapshot.engine, reason_code: 'send_unconfirmed',
    };
    const result = { id: review.id, phase: 'click_attempted', outcome: 'unknown', reported: true };
    expect(mailReview([review])).toBe(review);
    expect(needsAttention(result, [review])).toBe(true);
    expect(recoveryStep(false, review)).toBeNull();
    expect(needsAttention(result, [])).toBe(false);
    expect(needsAttention({ ...result, outcome: 'sent' }, [])).toBe(false);
  });

  it('Thunderbird 提交后本机完成，未上传时仅补传，历史发送回执仍显示已发送', () => {
    const result = {
      id: 'submitted', phase: 'click_attempted', snapshot: thunderbird, outcome: 'submitted',
      reason_code: 'thunderbird_submitted', reported: true,
    };
    expect(executionLabel(result)).toBe('已提交发送');
    expect(completedLocally(result)).toBe(true);
    expect(needsAttention(result)).toBe(false);
    expect(needsAttention({ ...result, reported: false })).toBe(true);
    expect(recoveryStep(false)).toBeNull();
    for (const reason_code of ['thunderbird_sent_confirmed', 'thunderbird_sent_folder_confirmed']) {
      expect(executionLabel({ ...result, outcome: 'sent', reason_code })).toBe('已发送');
    }
  });

  it.each([
    ['failed', 'thunderbird_send_failed', '发送失败'],
    ['unknown', 'thunderbird_compose_open', '需要检查'],
    ['unknown', 'thunderbird_interrupted', '结果待核对'],
  ])('Thunderbird %s %s 需处理，状态为 %s', (outcome, reason_code, label) => {
    const result = { id: 'job', phase: 'click_attempted', snapshot: thunderbird, outcome, reason_code, reported: true };
    expect(executionLabel(result)).toBe(label);
    expect(needsAttention(result)).toBe(true);
    expect(completedLocally(result)).toBe(false);
    if (outcome === 'unknown') expect(executionLabel(result, [])).toBe('结果见网页');
  });

  it('Thunderbird 确认发送后仅补传未上传的回执，未点击时保留需处理状态', () => {
    const sent = { id: 'sent', phase: 'click_attempted', outcome: 'sent', reason_code: 'thunderbird_sent_confirmed' };
    expect(needsAttention(sent)).toBe(true);
    expect(recoveryStep(true)).toBe('report');
    expect(needsAttention({ ...sent, reported: true }, [])).toBe(false);
    expect(needsAttention({ id: 'not-sent', phase: 'preflight', outcome: 'needs_action',
      reason_code: 'thunderbird_not_clicked', reported: true }, [])).toBe(true);
  });

  it('旧版预填邮件保留待核对状态，不阻止新任务，也不改变核对顺序', () => {
    expect(isLegacyGmailDraft(draft)).toBe(true);
    const review: ExecutionHold = {
      id: 'draft', task_id: 'task', status: 'unknown', wait_seconds: 0, channel: 'gmail', reason_code: 'gmail_draft_opened',
    };
    const result = { id: review.id, phase: 'gmail_handoff', outcome: 'unknown', reported: true };
    const lost = { ...review, engine: draft.engine, reason_code: 'send_unconfirmed' };
    const newer = { ...lost, id: 'auto', channel: thunderbird.channel, engine: thunderbird.engine };
    expect(mailReview([review])).toBe(review);
    expect(mailReview([newer, lost])).toBe(newer);
    expect(mailReview([lost, newer])).toBe(lost);
    expect(recoveryStep(false, lost)).toBeNull();
    expect(mailReview([{ ...review, status: 'claimed' }])).toBeUndefined();
    expect(mailReview([{ ...review, channel: 'whatsapp' }])).toBeUndefined();
    expect(mailReview([])).toBeUndefined();
    expect(needsAttention(result, [review])).toBe(true);
    expect(recoveryStep(false, review)).toBeNull();
    expect(needsAttention(result, [])).toBe(false);
    expect(needsAttention({ ...result, reported: false }, [])).toBe(true);
  });

  it('发件人按原始快照显示，不把当前账号与旧版已验证地址混在一起', () => {
    expect(mailHistorySender(thunderbird)).toBe('Thunderbird 当前账号');
    expect(mailHistorySender(thunderbird, identity.address)).toBe('Thunderbird 当前账号');
    expect(mailHistorySender(automatic)).toBe('Gmail 当前登录账号');
    expect(mailHistorySender(automatic, identity.address)).toBe('Gmail 当前登录账号');
    expect(mailHistorySender(draft)).toBe('以 Gmail 实际发件账号为准');
    expect(mailHistorySender(draft, identity.address)).toBe('以 Gmail 实际发件账号为准');
    expect(mailHistorySender(current, identity.address)).toBe(identity.address);
    expect(mailHistorySender(current)).toBe('未核对');
    expect(mailHistorySender({ channel: 'gmail', protocol: 4, sender: identity.address })).toBe(identity.address);
  });

  it('已有社媒任务继续支持当前账号与指定账号', () => {
    expect(senderMatches({ channel: 'facebook', sender_mode: 'current_app', sender: 'Facebook 当前登录账号' }, '', {})).toBe(true);
    expect(senderMatches({ channel: 'instagram', sender: 'seller' }, '', { instagram: 'other' })).toBe(false);
    expect(senderMatches({ sender: '+44123456789' }, '+44123456789', {})).toBe(true);
  });
});
