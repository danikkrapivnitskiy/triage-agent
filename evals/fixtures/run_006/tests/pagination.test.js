const { pageCount, sliceItems, pageLabel } = require('../src/pagination');

const items = Array.from({ length: 25 }, (_, i) => ({ id: i + 1 }));

describe('pagination', () => {
  test('splits 25 items into pages of 10', () => {
    expect(pageCount(items.length, 10)).toBe(3);
  });

  test('last page holds the remainder', () => {
    expect(sliceItems(items, 3, 10)).toHaveLength(5);
  });

  test('labels the first page', () => {
    expect(pageLabel(1, 3)).toBe('Page 1 of 3');
  });
});
