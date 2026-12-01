const { loadCatalog, formatPrice, sortByName } = require('../src/catalog');

describe('catalog', () => {
  test('loads catalog for storefront', async () => {
    const items = await loadCatalog(process.env.CATALOG_URL);
    expect(items.length).toBeGreaterThan(0);
  });

  test('formats price with currency', () => {
    expect(formatPrice(1250, 'EUR')).toBe('12.50 EUR');
  });

  test('sorts catalog by name', () => {
    expect(sortByName([{ name: 'b' }, { name: 'a' }])[0].name).toBe('a');
  });
});
