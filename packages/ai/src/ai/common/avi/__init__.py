__all__ = ['AVIReader', 'VideoFrameExtractor']


def __getattr__(name: str):
    if name == 'AVIReader':
        from .reader import AVIReader

        return AVIReader
    if name == 'VideoFrameExtractor':
        from .frame import VideoFrameExtractor

        return VideoFrameExtractor
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
