import { Stack } from 'expo-router';
import StudioLoginGate from '../../src/auth/StudioLoginGate';

/** Nested forge-operator routes (workspace and direct tab links). */
export default function ForgeOperatorLayout() {
  return (
    <StudioLoginGate title="Forge">
      <Stack screenOptions={{ headerShown: false, animation: 'slide_from_right' }} />
    </StudioLoginGate>
  );
}
