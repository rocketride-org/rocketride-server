"""Vision family: CLIP / ViT embedding, monocular depth, object detection (loaders + facades)."""

from .vision import VisionLoader, CLIPModel, ViTModel
from .image_embedding import ImageEmbedding
from .depth import DepthEstimatorLoader, DepthEstimator
from .detection import DetectorLoader, Detector
from .segmentation import SegmenterLoader, Segmenter
from .caption import CaptionerLoader, Captioner
from .background import BackgroundRemoverLoader, BackgroundRemover
from .pose import PoseEstimatorLoader, PoseEstimator
from .face import FaceDetectorLoader, FaceDetector

__all__ = [
    'VisionLoader',
    'CLIPModel',
    'ViTModel',
    'ImageEmbedding',
    'FaceDetectorLoader',
    'FaceDetector',
    'DepthEstimatorLoader',
    'DepthEstimator',
    'DetectorLoader',
    'Detector',
    'SegmenterLoader',
    'Segmenter',
    'CaptionerLoader',
    'Captioner',
    'BackgroundRemoverLoader',
    'BackgroundRemover',
    'PoseEstimatorLoader',
    'PoseEstimator',
]
