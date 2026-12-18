import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useRouter } from 'expo-router';
import Svg, { Circle, Defs, G, LinearGradient, Path, Rect, Stop } from 'react-native-svg';
import { checkMe, getAuthEpoch, subscribeAuthChanges } from '../auth/gameforgeAuth';
import { gatewayHistory } from '../forgeGateway/history';
import { MAIN_DESKS } from './workspaceIndex';

/** A local illustration. No image request is made during startup. */
function Ridge() {
  return <Svg width="100%" height="100%" viewBox="0 0 480 260" preserveAspectRatio="xMidYMid slice">
    <Defs>
      <LinearGradient id="ridge-sky" x1="0" y1="0" x2="0" y2="1">
        <Stop stopColor="#22294D"/><Stop offset=".63" stopColor="#9C709B"/><Stop offset="1" stopColor="#F7B57C"/>
      </LinearGradient>
    </Defs>
    <Rect width="480" height="260" fill="url(#ridge-sky)" />
    <Circle cx="320" cy="101" r="83" fill="#FCBC8E" opacity=".12"/>
    <Circle cx="320" cy="101" r="61" fill="#F9AC72" opacity=".20"/>
    <Circle cx="320" cy="101" r="50" fill="#FFE0A5"/>
    {Array.from({length: 36}, (_,i) =>
      <Circle key={i} cx={(i*107+21)%480} cy={12+(i*37)%109} r={i%4===0?1.4:.65} fill="#FFEED5" />)}
    <Path d="M0 140L63 87 91 108 128 94 166 129 205 104 274 164 365 119 402 132 463 80 480 92V260H0Z" fill="#695C87"/>
    <Path d="M0 163L87 118 152 175 179 156 219 183 322 166 384 129 428 149 480 111V260H0Z" fill="#454A72"/>
    <Path d="M0 177Q62 129 150 186T300 182L390 160 480 147V260H0Z" fill="#293958"/>
    <Path d="M168 260L203 189 221 178 276 174 295 153 366 155 392 174 443 183 480 195V260Z" fill="#15233C"/>
    <Path d="M184 223L205 189 233 180 273 177 295 153 377 159 397 177 374 169 301 166 280 184 219 198Z" fill="#54837F"/>
    <Path d="M211 260Q337 218 281 201T313 164Q285 183 312 198T268 260" fill="#AB8E8E"/>
    <G fill="#18283E">
      <Path d="M282 156V98H314V131H351V160Z"/>
      <Path d="M275 99L298 60 321 99ZM310 131L330 109 359 132Z"/>
      <Path d="M297 71V39H299V71Z"/>
    </G>
    <Path d="M299 40L327 45 299 53Z" fill="#FF996D"/>
    <Path d="M295 121V109Q298 103 301 109V121ZM327 151V140H333V151ZM346 151V140H340V151Z" fill="#FFD182"/>
    <Path d="M194 75Q203 74 207 81Q211 74 222 73M228 61Q235 60 239 65Q243 59 249 60" stroke="#202942" strokeWidth="2" fill="none"/>
    {[0,34,63,103,140,177,390,420,458,474].map((x,i) =>
      <Path key={x} transform={'translate('+x+' '+(i<6?208+i*8:254-i*6)+') scale('+(1+(i*7%4)*.38)+')'}
        d="M-3 30V0H-18L-9-17H-15L-6-36H-10L0-56 10-36H6L15-17H9L18 0H3V30Z" fill="#0C192A" />)}
    <Path d="M0 195L81 211 164 241 206 260H0ZM323 260L393 210 480 187V260Z" fill="#0C192A" />
  </Svg>;
}

export default function StudioStart({ wide }: { wide: boolean }) {
  const router = useRouter();
  const epoch = React.useSyncExternalStore(subscribeAuthChanges, getAuthEpoch, getAuthEpoch);
  const [session, setSession] = React.useState<{ epoch: number; signedIn: boolean; latest?: string; unavailable?: boolean }>();
  React.useEffect(() => {
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && epoch === getAuthEpoch();
    void checkMe(controller.signal).then(async identity => {
      if (!current()) return;
      const account = { epoch, signedIn: identity.authenticated, unavailable: identity.observed === false };
      setSession(account);
      if (identity.authenticated) {
        const latest = await gatewayHistory(epoch).then(rows => rows[0]?.id, () => undefined);
        if (current()) setSession({ ...account, latest });
      }
    }).catch(() => { if (current()) setSession({ epoch, signedIn: false, unavailable: true }); });
    return () => controller.abort();
  }, [epoch]);
  const account = session?.epoch === epoch ? session : null;
  const latest = account?.latest;
  function open(target: string) {
    if (getAuthEpoch() === epoch) router.push(target as never);
  }
  return <View style={s.stack}>
    <View style={[s.hero, wide && s.wide]}>
      <View style={[s.art, wide && s.artWide]}><Ridge /></View>
      <View style={s.content}>
        <Text style={s.eyebrow}>GAME STUDIO</Text>
        <Text accessibilityRole="header" style={[s.heading, wide && s.big]}>What will you build?</Text>
        <Text style={s.lead}>Start with a brief, tune the rules in Forge and take your game into Godot.</Text>
        <View style={s.actions}>
          <Pressable testID="studio-new-game" accessibilityRole="button" onPress={() => open('/new-game')}
            style={({ pressed }) => [s.primary, pressed && s.pressed]}>
            <Text style={s.primaryLabel}>Create a game  →</Text>
          </Pressable>
          {account && <Pressable accessibilityRole="button" testID="studio-resume"
            onPress={() => open(latest ? '/new-game?build=' + encodeURIComponent(latest)
              : account.unavailable ? '/setup' : account.signedIn ? '/skeleton-studio' : '/sign-in?returnTo=%2Fproduct')}
            style={({ pressed }) => [s.secondary, pressed && s.pressed]}>
            <Text style={s.secondaryLabel}>{latest ? 'Reopen last build' : account.unavailable ? 'Check setup' : account.signedIn ? 'My projects' : 'Sign in'}</Text>
          </Pressable>}
        </View>
      </View>
    </View>
    <View style={s.tools}>
      {MAIN_DESKS.map(({ title, href, description }) =>
        <Pressable key={href} accessibilityRole="button" testID={'studio-open-' + title.toLowerCase()}
          onPress={() => open(href)} style={({ pressed }) => [s.tool, wide && s.toolWide, pressed && s.pressed]}>
          <Text style={s.title}>{title}  ↗</Text>
          <Text style={s.detail}>{description}</Text>
        </Pressable>)}
    </View>
  </View>;
}

const s = StyleSheet.create({
  stack: { gap: 14 },
  hero: { backgroundColor: '#101D2E', borderRadius: 20, overflow: 'hidden', borderWidth: 1, borderColor: '#263951' },
  wide: { flexDirection: 'row-reverse', alignItems: 'stretch' },
  art: { height: 150, width: '100%', backgroundColor: '#303858' },
  artWide: { width: '43%', height: 'auto', minHeight: 254 },
  content: { flexGrow: 1, flexShrink: 1, justifyContent: 'center', padding: 24, gap: 10 },
  eyebrow: { color: '#A6F3D3', letterSpacing: 2.3, fontWeight: '800', fontSize: 11 },
  heading: { color: '#F6F9FD', fontWeight: '800', fontSize: 29, letterSpacing: -1 },
  big: { fontSize: 38 },
  lead: { maxWidth: 410, fontSize: 16, lineHeight: 23, color: '#C4D3E6' },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: 10, marginTop: 10 },
  primary: { minHeight: 46, borderRadius: 10, paddingHorizontal: 16, justifyContent: 'center', backgroundColor: '#A6F3D3' },
  primaryLabel: { color: '#0E302A', fontSize: 15, fontWeight: '800' },
  secondary: { minHeight: 46, borderRadius: 10, paddingHorizontal: 16, justifyContent: 'center', borderWidth: 1, borderColor: '#4E667F' },
  secondaryLabel: { color: '#ECF4FF', fontSize: 14, fontWeight: '700' },
  tools: { flexDirection: 'row', flexWrap: 'wrap', gap: 10 },
  tool: { flexGrow: 1, flexBasis: '44%', padding: 15, gap: 8, borderWidth: 1, borderColor: '#25344C', backgroundColor: '#101725', borderRadius: 14 },
  toolWide: { flexBasis: '16%' },
  title: { fontSize: 16, color: '#D7E7FE', fontWeight: '700' },
  detail: { fontSize: 13, lineHeight: 19, color: '#B2C1D6' },
  pressed: { opacity: 0.74 },
});
