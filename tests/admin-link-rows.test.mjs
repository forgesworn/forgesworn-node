import assert from 'node:assert/strict'
import test from 'node:test'

import { linkRows } from '../admin/network.js'

const status = {
  peerConnected: false,
  activeStreams: 0,
  maxStreams: 128,
  refusedCapacity: 0,
  setupFailures: 0,
}
const failureRows = link => Object.fromEntries(linkRows(link)
  .filter(([label]) => label.startsWith('Failed attempts') || label.startsWith('Reason for the latest')))

test('the Link rows show why the home adapter cannot reach its edge', () => {
  assert.deepEqual(failureRows({ ...status, connectFailures: 4, lastConnectFailure: 'timeout' }), {
    'Failed attempts to reach the edge since start': 4,
    'Reason for the latest failed attempt': 'timeout',
  })
  assert.deepEqual(failureRows({ ...status, connectFailures: 0, lastConnectFailure: null }), {
    'Failed attempts to reach the edge since start': 0,
    'Reason for the latest failed attempt': 'None',
  })
})

test('the Link rows leave failures blank for adapters that do not report them', () => {
  for (const link of [status, null]) {
    assert.deepEqual(failureRows(link), {
      'Failed attempts to reach the edge since start': undefined,
      'Reason for the latest failed attempt': undefined,
    })
  }
})
