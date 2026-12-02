<!-- 文件用途：在车机桌面显示透明桌宠，并播放待机、音乐、点击和拖动动效。 -->
<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { clampPosition, desktopPetState, persistDesktopPlacement } from "@/stores/desktopPetStore";
import type { DesktopPet } from "@/types";

const props = defineProps<{ pet: DesktopPet }>();
const area = ref<HTMLElement | null>(null);
const motion = ref<"idle" | "music" | "click" | "drag">(desktopPetState.musicPlaying ? "music" : "idle");
// 记录按下时的坐标，短按和拖动只会触发其中一种动作。
let pointer: { id: number; clientX: number; clientY: number; x: number; y: number } | null = null;
let audio: AudioContext | undefined;
onBeforeUnmount(() => { if (audio) void audio.close(); });

function settleMotion() {
  motion.value = desktopPetState.musicPlaying ? "music" : "idle";
}

watch(() => desktopPetState.musicPlaying, (playing) => {
  if (playing && motion.value === "idle") settleMotion();
});

function playClick() {
  if (motion.value === "click") return;
  motion.value = "click";
  if (props.pet.species === "bird") chirp();
}

function chirp() {
  if (!window.AudioContext) return;
  audio ??= new AudioContext();
  void audio.resume().catch(() => {});
  const start = audio.currentTime;
  for (const delay of [0, 0.11]) {
    const tone = audio.createOscillator();
    const volume = audio.createGain();
    const at = start + delay;
    tone.frequency.setValueAtTime(2050, at);
    tone.frequency.exponentialRampToValueAtTime(3550, at + 0.045);
    tone.frequency.exponentialRampToValueAtTime(2250, at + 0.09);
    volume.gain.setValueAtTime(0.001, at);
    volume.gain.exponentialRampToValueAtTime(0.07, at + 0.022);
    volume.gain.exponentialRampToValueAtTime(0.001, at + 0.09);
    tone.connect(volume).connect(audio.destination);
    tone.start(at);
    tone.stop(at + 0.1);
  }
}

function startPointer(event: PointerEvent) {
  if (event.button !== 0 || pointer) return;
  const target = event.currentTarget as HTMLElement;
  target.setPointerCapture(event.pointerId);
  pointer = { id: event.pointerId, clientX: event.clientX, clientY: event.clientY, x: desktopPetState.x, y: desktopPetState.y };
}

function movePointer(event: PointerEvent) {
  if (pointer?.id !== event.pointerId || !area.value) return;
  const dx = event.clientX - pointer.clientX;
  const dy = event.clientY - pointer.clientY;
  if (motion.value !== "drag" && Math.hypot(dx, dy) < 9) return;
  motion.value = "drag";
  const target = event.currentTarget as HTMLElement;
  desktopPetState.x = clampPosition(pointer.x + dx / Math.max(1, area.value.clientWidth - target.offsetWidth));
  desktopPetState.y = clampPosition(pointer.y + dy / Math.max(1, area.value.clientHeight - target.offsetHeight));
}

function endPointer(event: PointerEvent) {
  if (pointer?.id !== event.pointerId) return;
  pointer = null;
  if (motion.value === "drag") {
    persistDesktopPlacement();
    settleMotion();
  } else if (event.type === "pointerup") {
    playClick();
  }
}
</script>

<template>
  <div ref="area" class="desktop-pet-layer">
    <button
      class="desktop-companion"
      :aria-label="`${pet.name}，点击互动或拖动`"
      :data-motion="motion"
      :data-species="pet.species"
      data-testid="desktop-pet-companion"
      :style="{ '--pet-x': `${desktopPetState.x * 100}%`, '--pet-y': `${desktopPetState.y * 100}%` }"
      @pointerdown.stop="startPointer"
      @pointermove.stop="movePointer"
      @pointerup.stop="endPointer"
      @pointercancel.stop="endPointer"
      @lostpointercapture="endPointer"
      @click.stop="($event.detail === 0) && playClick()"
    >
      <span v-if="motion === 'click'" class="pet-bubble">{{ pet.species === "bird" ? "啾啾！" : "陪我玩呀！" }}</span>
      <span v-if="motion === 'music'" class="pet-note" aria-hidden="true">♪</span>
      <img
        :src="pet.image_url"
        alt=""
        draggable="false"
        @animationend="motion === 'click' && settleMotion()"
        @animationiteration="motion === 'music' && !desktopPetState.musicPlaying && settleMotion()"
      />
      <span class="pet-name">{{ pet.name }}</span>
    </button>
  </div>
</template>

<style scoped>
.desktop-pet-layer {
  position: absolute;
  inset: max(55px, 7vh) 16px max(116px, 17vh);
  z-index: 20;
  pointer-events: none;
}

.desktop-companion {
  position: absolute;
  left: var(--pet-x);
  top: var(--pet-y);
  display: grid;
  justify-items: center;
  width: clamp(98px, 21vh, 186px);
  touch-action: none;
  cursor: grab;
  padding: 0;
  pointer-events: auto;
}

.desktop-companion,
.desktop-companion:active:not(:disabled) {
  transform: translate(calc(-1 * var(--pet-x)), calc(-1 * var(--pet-y)));
}

.desktop-companion[data-motion="drag"] { cursor: grabbing; }
.desktop-companion img {
  display: block;
  width: 100%;
  height: clamp(90px, 19vh, 172px);
  object-fit: contain;
  object-position: bottom;
  filter: drop-shadow(0 9px 6px #14233969);
  transform-origin: center 92%;
  pointer-events: none;
}

[data-motion="idle"] img { animation: pet-idle 3.1s ease-in-out infinite; }
[data-motion="music"] img { animation: pet-music 0.95s ease-in-out infinite; }
[data-motion="click"] img { animation: pet-pounce 0.85s ease-in-out both; }
[data-motion="click"][data-species="dog"] img { animation-name: pet-greet; }
[data-motion="click"][data-species="bird"] img { animation-name: pet-peck; }
[data-motion="drag"] img { animation: pet-swing 0.5s ease-in-out infinite; }
[data-motion="drag"][data-species="bird"] img { animation-name: pet-flutter; }

.pet-name,
.pet-bubble {
  padding: 4px 10px;
  border-radius: 18px;
  background: #ffffffec;
  color: #172036;
  box-shadow: 0 3px 10px #24375d26;
  font-size: 12px;
  font-weight: 650;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  pointer-events: none;
}

.pet-bubble { position: absolute; bottom: 100%; margin-bottom: 5px; }
.pet-note { position: absolute; right: 0; top: 3%; color: #4b52a2; text-shadow: 0 0 5px #fff; font-size: 28px; }

@keyframes pet-idle {
  0%, 100% { transform: scale(1); }
  50% { transform: scale(1.012, 1.028); }
}
@keyframes pet-music {
  0%, 100% { transform: rotate(0deg); }
  25% { transform: rotate(-8deg) translateY(-4%); }
  75% { transform: rotate(8deg) translateY(-4%); }
}
@keyframes pet-pounce {
  0%, 100% { transform: none; }
  24% { transform: scale(1.06, 0.91); }
  57% { transform: translate(10%, -19%) rotate(-9deg) scale(1.09); }
  80% { transform: translateY(-4%) rotate(4deg); }
}
@keyframes pet-greet {
  0%, 100% { transform: none; }
  35% { transform: translateY(-12%) scale(1.16) rotate(-5deg); }
  65% { transform: translateY(-5%) scale(1.1) rotate(6deg); }
}
@keyframes pet-peck {
  0%, 100% { transform: none; }
  32%, 65% { transform: translateY(-4%) rotate(-13deg); }
  48%, 83% { transform: translateY(-10%) rotate(4deg); }
}
@keyframes pet-swing {
  0%, 100% { transform: translateY(-11%) rotate(-6deg); }
  50% { transform: translateY(-15%) rotate(7deg); }
}
@keyframes pet-flutter {
  0%, 100% { transform: translateY(-9%) rotate(-9deg) scale(1.08, 0.96); }
  50% { transform: translateY(-20%) rotate(6deg) scale(0.94, 1.08); }
}
</style>
