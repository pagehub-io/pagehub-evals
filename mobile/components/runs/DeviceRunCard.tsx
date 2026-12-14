import React from 'react';
import { Linking, StyleSheet, Text, TouchableOpacity, View } from 'react-native';

import { useTheme } from '@/contexts/ThemeContext';
import {
  isSafeHttpUrl,
  type DeviceCheckResult,
  type DeviceRunPayload,
} from './deviceRunTypes';

function statusColor(
  theme: ReturnType<typeof useTheme>['theme'],
  status: DeviceRunPayload['status'],
): string {
  switch (status) {
    case 'passed':
      return theme.colors.success;
    case 'failed':
    case 'errored':
      return theme.colors.danger;
    case 'queued':
    case 'running':
      return theme.colors.primary;
    default:
      return theme.colors.warning;
  }
}

function checkGlyph(status: DeviceCheckResult['status']): string {
  if (status === 'passed') return '✓';
  if (status === 'skipped') return '–';
  return '✕';
}

function artifactLabel(url: string, idx: number): string {
  const clean = url.split('?')[0];
  const tail = clean.split('/').filter(Boolean).pop();
  return tail || `artifact-${idx + 1}`;
}

export function DeviceRunCard({ deviceRun }: { deviceRun: DeviceRunPayload }) {
  const { theme } = useTheme();
  const styles = createStyles(theme);
  const passedCount = deviceRun.checks.filter((c) => c.status === 'passed').length;
  const badgeBg = statusColor(theme, deviceRun.status);

  const openArtifact = (url: string) => {
    if (isSafeHttpUrl(url)) {
      void Linking.openURL(url);
    }
  };

  return (
    <View style={styles.card}>
      <View style={styles.headerRow}>
        <View style={styles.chipRow}>
          <View style={[styles.chip, { backgroundColor: badgeBg }]}>
            <Text style={styles.chipText}>{deviceRun.status}</Text>
          </View>
          <View style={styles.platformChip}>
            <Text style={styles.platformChipText}>{deviceRun.platform.toUpperCase()}</Text>
          </View>
          <Text style={styles.version}>v{deviceRun.app_version}</Text>
        </View>
        <Text style={styles.meta}>{deviceRun.metered_minutes.toFixed(1)} min</Text>
      </View>

      <Text style={styles.summary}>
        checks: {passedCount}/{deviceRun.checks.length} passed · crashes:{' '}
        <Text
          style={
            deviceRun.crashes.length > 0 ? { color: theme.colors.danger, fontWeight: '700' } : undefined
          }
        >
          {deviceRun.crashes.length}
        </Text>
        {deviceRun.provider ? ` · ${deviceRun.provider}` : ''}
      </Text>

      {deviceRun.error ? <Text style={styles.errorText}>{deviceRun.error}</Text> : null}

      {deviceRun.checks.length > 0 && (
        <View style={styles.section}>
          {deviceRun.checks.map((chk, idx) => (
            <View key={`${chk.name}-${idx}`} style={styles.checkRow}>
              <Text style={styles.checkGlyph}>{checkGlyph(chk.status)}</Text>
              <View style={{ flex: 1 }}>
                <Text style={styles.checkName}>
                  {chk.name}
                  {chk.duration_ms > 0 ? ` · ${chk.duration_ms}ms` : ''}
                  {chk.device ? ` · ${chk.device}` : ''}
                </Text>
                {chk.message ? <Text style={styles.checkMsg}>{chk.message}</Text> : null}
              </View>
            </View>
          ))}
        </View>
      )}

      {deviceRun.crashes.length > 0 && (
        <View style={styles.crashBox}>
          <Text style={styles.crashTitle}>Crashes ({deviceRun.crashes.length})</Text>
          {deviceRun.crashes.map((crash, idx) => (
            <Text key={`${crash.process}-${idx}`} style={styles.crashItem}>
              {crash.process}
              {crash.signal ? ` (${crash.signal})` : ''}: {crash.message}
            </Text>
          ))}
        </View>
      )}

      {deviceRun.artifact_urls.length > 0 && (
        <View style={styles.artifactRow}>
          <Text style={styles.artifactLabel}>Artifacts:</Text>
          {deviceRun.artifact_urls.map((url, idx) => (
            <TouchableOpacity key={`${url}-${idx}`} onPress={() => openArtifact(url)}>
              <Text style={styles.artifactLink}>{artifactLabel(url, idx)}</Text>
            </TouchableOpacity>
          ))}
        </View>
      )}
    </View>
  );
}

function createStyles(theme: ReturnType<typeof useTheme>['theme']) {
  return StyleSheet.create({
    card: {
      backgroundColor: theme.colors.background,
      borderColor: theme.colors.border,
      borderWidth: 1,
      borderRadius: 6,
      padding: 10,
      gap: 6,
      marginTop: 4,
    },
    headerRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
    chipRow: { flexDirection: 'row', alignItems: 'center', gap: 6, flexWrap: 'wrap' },
    chip: { paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 },
    chipText: { color: '#ffffff', fontSize: 11, fontWeight: '700' },
    platformChip: {
      paddingHorizontal: 6,
      paddingVertical: 2,
      borderRadius: 4,
      borderWidth: 1,
      borderColor: theme.colors.border,
    },
    platformChipText: { fontSize: 11, fontWeight: '600', color: theme.colors.text },
    version: { fontFamily: 'monospace', fontSize: 12, color: theme.colors.text },
    meta: { fontFamily: 'monospace', fontSize: 12, color: theme.colors.textMuted },
    summary: { fontSize: 12, color: theme.colors.textMuted },
    errorText: { fontSize: 12, color: theme.colors.danger },
    section: { gap: 4, paddingLeft: 4 },
    checkRow: { flexDirection: 'row', alignItems: 'flex-start', gap: 6 },
    checkGlyph: { fontSize: 12, color: theme.colors.text, width: 12 },
    checkName: { fontSize: 12, color: theme.colors.text },
    checkMsg: { fontSize: 11, color: theme.colors.textMuted },
    crashBox: {
      borderColor: theme.colors.danger,
      borderWidth: 1,
      borderRadius: 4,
      padding: 8,
      gap: 4,
    },
    crashTitle: { fontSize: 12, fontWeight: '700', color: theme.colors.danger },
    crashItem: { fontFamily: 'monospace', fontSize: 11, color: theme.colors.text },
    artifactRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
    artifactLabel: { fontSize: 12, color: theme.colors.textMuted },
    artifactLink: { fontSize: 12, color: theme.colors.primary, textDecorationLine: 'underline' },
  });
}
