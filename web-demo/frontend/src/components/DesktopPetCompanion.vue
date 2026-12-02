<!-- 文件用途：在车机桌面显示透明桌宠，并播放待机、音乐、点击和拖动动效。 -->
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { clampPosition, desktopPetState, persistDesktopPlacement } from "@/stores/desktopPetStore";
import type { DesktopPet, DesktopPetMotion } from "@/types";

const props = defineProps<{ pet: DesktopPet }>();
const area = ref<HTMLElement | null>(null);
const motion = ref<DesktopPetMotion>(desktopPetState.musicPlaying ? "music" : "idle");
const visibleMotion = ref<DesktopPetMotion | null>(null);
const videos: Partial<Record<DesktopPetMotion, HTMLVideoElement>> = {};
let playback = 0;
// 记录按下时的坐标，短按和拖动只会触发其中一种动作。
let pointer: { id: number; clientX: number; clientY: number; x: number; y: number } | null = null;
let audio: AudioContext | undefined;
onMounted(playMotion);
onBeforeUnmount(() => {
  playback += 1;
  for (const video of Object.values(videos)) video.pause();
  if (audio) void audio.close();
});

function settleMotion() {
  motion.value = desktopPetState.musicPlaying ? "music" : "idle";
}

watch(() => desktopPetState.musicPlaying, (playing) => {
  if (playing && motion.value === "idle") settleMotion();
  if (!playing && motion.value === "music" && visibleMotion.value !== "music") settleMotion();
});
watch(motion, playMotion, { flush: "post" });

function bindVideo(slot: DesktopPetMotion, element: unknown) {
  if (element instanceof HTMLVideoElement) videos[slot] = element;
}

function playMotion() {
  const revision = ++playback;
  const slot = motion.value;
  visibleMotion.value = null;
  for (const video of Object.values(videos)) video.pause();
  const video = videos[slot];
  if (!video) return;
  video.currentTime = 0;
  void video.play().catch(() => {
    if (revision === playback) onVideoError(slot);
  });
}

function onVideoError(slot: DesktopPetMotion) {
  if (slot !== motion.value) return;
  visibleMotion.value = null;
  if (slot === "click") settleMotion();
}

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
      <span class="pet-media">
        <img
          v-show="visibleMotion !== motion"
          :src="motion === 'drag' ? pet.drag_pose_url : pet.image_url"
          alt=""
          draggable="false"
        />
        <video
          v-for="(url, slot) in pet.videos"
          :key="slot"
          :ref="(element) => bindVideo(slot, element)"
          :class="{ visible: visibleMotion === slot && motion === slot }"
          :src="url"
          :loop="slot === 'idle' || slot === 'drag' || (slot === 'music' && desktopPetState.musicPlaying)"
          :data-motion-video="slot"
          muted
          playsinline
          preload="auto"
          aria-hidden="true"
          @playing="motion === slot && (visibleMotion = slot)"
          @ended="motion === slot && settleMotion()"
          @error="onVideoError(slot)"
        ></video>
      </span>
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
.pet-media {
  position: relative;
  display: block;
  width: 100%;
  aspect-ratio: 1;
  filter: drop-shadow(0 9px 6px #14233969);
  pointer-events: none;
}
.pet-media img,
.pet-media video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
.pet-media video { opacity: 0; }
.pet-media video.visible { opacity: 1; }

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

</style>
