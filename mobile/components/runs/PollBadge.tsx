import React from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/contexts/ThemeContext';
import type { RunPollResult } from '@/services/api';

function formatElapsed(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const mins = Math.floor(ms / 60_000);
  const secs = Math.round((ms % 60_000) / 1000);
  return `${mins}m ${secs}s`;
}

function formatLastValue(value: unknown): string {
  if (typeof value === 'object' && value !== null) {
    try {
      return JSON.stringify(value) ?? String(value);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

export function PollBadge({ poll }: { poll: RunPollResult }) {
  const { theme } = useTheme();
  const stateLabel = poll.terminal_reached
    ? 'terminal'
    : poll.timed_out
    ? 'timed out'
    : 'stopped';
  const borderColor = poll.timed_out
    ? theme.colors.danger
    : poll.terminal_reached
    ? theme.colors.primary
    : theme.colors.warning;

  return (
    <View style={[styles.badge, { borderColor, backgroundColor: theme.colors.background }]}>
      <Text style={[styles.text, { color: theme.colors.textMuted }]}>
        poll_until: {poll.polls} poll{poll.polls === 1 ? '' : 's'} · {formatElapsed(poll.elapsed_ms)}{' '}
        · {stateLabel}
        {poll.last_value !== undefined && poll.last_value !== null
          ? ` (${formatLastValue(poll.last_value)})`
          : ''}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  badge: {
    alignSelf: 'flex-start',
    borderWidth: 1,
    borderRadius: 4,
    paddingHorizontal: 8,
    paddingVertical: 3,
  },
  text: {
    fontFamily: 'monospace',
    fontSize: 11,
  },
});
