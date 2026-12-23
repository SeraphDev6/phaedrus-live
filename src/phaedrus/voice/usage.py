"""Adds up what a call used, from the metrics Pipecat's services report."""

from __future__ import annotations

from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import LLMUsageMetricsData, STTUsageMetricsData, TTSUsageMetricsData
from pipecat.observers.base_observer import BaseObserver, FramePushed

from phaedrus.core.costs import Usage


class UsageMeter(BaseObserver):
    def __init__(self, usage: Usage, **kwargs):
        super().__init__(**kwargs)
        self.usage = usage
        self._seen: set[int] = set()

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        # A frame is pushed once per hop through the pipeline. Count it once.
        if not isinstance(frame, MetricsFrame) or frame.id in self._seen:
            return
        self._seen.add(frame.id)
        for item in frame.data:
            if isinstance(item, LLMUsageMetricsData):
                self.usage.talker_input_tokens += item.value.prompt_tokens
                self.usage.talker_output_tokens += item.value.completion_tokens
            elif isinstance(item, TTSUsageMetricsData):
                self.usage.tts_characters += item.value
            elif isinstance(item, STTUsageMetricsData):
                self.usage.stt_seconds += item.value.audio_seconds
