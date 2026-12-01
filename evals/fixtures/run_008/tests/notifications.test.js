const { connect } = require('../src/socket');

describe('notifications', () => {
  test('delivers order update to subscribed client', async () => {
    const client = await connect('orders');
    const message = await client.nextMessage({ timeoutMs: 200 });
    expect(message.type).toBe('order.updated');
  });

  test('ignores messages for other channels', async () => {
    const client = await connect('invoices');
    const message = await client.nextMessage({ timeoutMs: 1000 });
    expect(message.channel).toBe('invoices');
  });

  test('reconnects after a dropped connection', async () => {
    const client = await connect('orders');
    await client.drop();
    expect(await client.isConnected()).toBe(true);
  });
});
