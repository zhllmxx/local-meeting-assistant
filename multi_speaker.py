"""Identify anonymous speakers within one capture session using local models."""

from pathlib import Path

import numpy as np
import sherpa_onnx


SAMPLE_RATE = 16000
MIN_VOICE_SAMPLES = SAMPLE_RATE


class SpeakerTracker:
    def __init__(self, models_dir: Path) -> None:
        segmentation = models_dir / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
        embedding = models_dir / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
        if not segmentation.is_file() or not embedding.is_file():
            raise RuntimeError("缺少多人分离模型，请按 README 安装本地模型后重试。")
        embedding_config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(embedding), num_threads=2)
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(segmentation), window_shift_ratio=0.1,
                ),
                num_threads=2,
            ),
            embedding=embedding_config,
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=0.5),
            min_duration_on=0.3,
            min_duration_off=0.4,
        )
        if not config.validate():
            raise RuntimeError("多人分离模型配置无效，请重新安装本地模型。")
        self.diarizer = sherpa_onnx.OfflineSpeakerDiarization(config)
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(embedding_config)
        self.profiles: dict[int, np.ndarray] = {}

    def _identify(self, samples: np.ndarray, *, allow_new: bool = True) -> int | None:
        if len(samples) < MIN_VOICE_SAMPLES:
            return None
        stream = self.extractor.create_stream()
        stream.accept_waveform(sample_rate=SAMPLE_RATE, waveform=samples)
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            return None
        embedding = np.asarray(self.extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(embedding))
        if not np.isfinite(norm) or norm == 0:
            return None
        embedding /= norm
        matches = sorted(
            ((float(np.dot(embedding, profile)), speaker) for speaker, profile in self.profiles.items()),
            reverse=True,
        )
        if matches and matches[0][0] >= 0.45:
            score, speaker = matches[0]
            # Leave marginal matches unlabeled instead of merging two voices.
            minimum_score = 0.55 if allow_new else 0.7
            if score < minimum_score or (len(matches) > 1 and score - matches[1][0] < 0.08):
                return None
            if allow_new:
                updated = 0.8 * self.profiles[speaker] + 0.2 * embedding
                self.profiles[speaker] = updated / np.linalg.norm(updated)
            return speaker
        if not allow_new:
            return None
        speaker = len(self.profiles) + 1
        self.profiles[speaker] = embedding
        return speaker

    def split(self, pcm: bytes) -> list[tuple[int | None, bytes]]:
        """Split a voiced PCM clip, covering it entirely even when attribution is uncertain."""
        pcm = pcm[:len(pcm) - len(pcm) % 2]
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if len(samples) < MIN_VOICE_SAMPLES:
            return [(None, pcm)]

        spans: list[tuple[int, int, int | None]] = []
        for segment in self.diarizer.process(samples).sort_by_start_time():
            start = max(0, round(segment.start * SAMPLE_RATE))
            end = min(len(samples), round(segment.end * SAMPLE_RATE))
            if end <= start:
                continue
            if spans and start < spans[-1][1]:
                prior_start, prior_end, prior_speaker = spans[-1]
                if end <= prior_end and end - start < SAMPLE_RATE // 2:
                    # A brief nested activation supplies too little voice to
                    # relabel a longer turn or reliably identify an interruption.
                    continue
                speaker = prior_speaker if prior_speaker == segment.speaker else None
                spans[-1] = (prior_start, max(prior_end, end), speaker)
            else:
                spans.append((start, end, segment.speaker))
        if not spans or (len(spans) == 1 and spans[0][1] - spans[0][0] < MIN_VOICE_SAMPLES):
            # The capture VAD heard speech, but the segmentation model could not
            # isolate enough of it. Reuse a strong match without updating identity.
            return [(self._identify(samples, allow_new=False), pcm)]

        voices: dict[int, list[np.ndarray]] = {}
        for start, end, speaker in spans:
            if speaker is not None:
                voices.setdefault(speaker, []).append(samples[start:end])
        labels = {speaker: self._identify(np.concatenate(parts)) for speaker, parts in voices.items()}

        # Split at the midpoint of gaps so the retained clips cover the original audio.
        parts: list[tuple[int | None, bytes]] = []
        start = 0
        for index, (_, speech_end, speaker) in enumerate(spans):
            end = (speech_end + spans[index + 1][0]) // 2 if index + 1 < len(spans) else len(samples)
            label = labels.get(speaker) if speaker is not None else None
            if parts and parts[-1][0] == label:
                parts[-1] = (label, parts[-1][1] + pcm[start * 2:end * 2])
            else:
                parts.append((label, pcm[start * 2:end * 2]))
            start = end
        return parts
