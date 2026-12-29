import { describe, expect, it } from "vitest";
import { canRecord, contactView, initiallyPicked } from "../src/lib/contact-ranking";

const recommended = { recommendation: "recommended" };
const backup = { recommendation: "backup" };
const review = { recommendation: "review" };
const declined = { recommendation: "not_recommended" };

describe("联系方式展示", () => {
  it("其他渠道有推荐时，仍展示所有已记录邮箱，按推荐级别稳定排序", () => {
    const items = [
      { channel: "email", recommendation: declined },
      { channel: "email", recommendation: null },
      { channel: "phone", recommendation: recommended },
      { channel: "email", recommendation: backup },
      { channel: "facebook", recommendation: review },
    ];
    const original = [...items];
    const all = contactView(items);
    expect(all.rows).toEqual([items[2], items[3], items[1], items[4], items[0]]);
    expect(all).toMatchObject({ canFilter: true, filtered: false, emailCount: 3, visibleEmails: 3 });
    const selected = contactView(items, true);
    expect(selected.rows).toEqual([items[2]]);
    expect(selected).toMatchObject({ filtered: true, emailCount: 3, visibleEmails: 0 });
    expect(items).toEqual(original);
  });

  it("候选按相同规则展示，推荐上限不限制可见邮箱数", () => {
    const candidates = [review, recommended, backup, recommended, declined].map(assessment => ({
      channel: "email", assessment,
    }));
    expect(contactView(candidates)).toMatchObject({ recommendedCount: 2, emailCount: 5, visibleEmails: 5 });
    expect(contactView(candidates, true).rows).toEqual([candidates[1], candidates[3]]);
  });

  it("无推荐、AI 不可用或所有项均为推荐时不隐藏数据", () => {
    for (const items of [
      [], [{ channel: "email" }], [{ channel: "email", assessment: review }],
      [{ channel: "email", recommendation: recommended }],
    ]) {
      expect(contactView(items, true)).toMatchObject({ rows: items, canFilter: false, filtered: false });
    }
  });

  it("仅预选未记录且未拒收的优先推荐项，其他候选供人工核对", () => {
    const available = { channel: "email", recorded: false, suppressed: false };
    const primary = { ...available, assessment: recommended };
    const candidates = [primary, ...[backup, review, declined].map(assessment => ({...available, assessment})),
      available, { ...primary, recorded: true }, { ...primary, suppressed: true }];
    expect(contactView(candidates).rows).toHaveLength(7);
    expect(candidates.filter(initiallyPicked)).toEqual([primary]);
    expect(candidates.filter(canRecord)).toEqual(candidates.slice(0, 5));
  });
});
