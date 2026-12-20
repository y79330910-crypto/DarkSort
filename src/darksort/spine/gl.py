"""Qt OpenGL backend for drawing the same sampled geometry as the raster backend."""

from __future__ import annotations

from array import array

from PySide6.QtGui import QColor, QImage, QOffscreenSurface, QOpenGLContext, QTransform
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLFramebufferObject,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
)
from shiboken6 import VoidPtr

from darksort.spine.model import BlendMode, Mesh
from darksort.spine.pose import Pose
from darksort.spine.render import Preview

GL_TRIANGLES = 0x0004
GL_ONE = 1
GL_ONE_MINUS_SRC_COLOR = 0x0301
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_DST_COLOR = 0x0306
GL_UNSIGNED_INT = 0x1405
GL_FLOAT = 0x1406
GL_BLEND = 0x0BE2
GL_COLOR_BUFFER_BIT = 0x4000

# Premultiplied atlas textures, composed over the preview's opaque background.
BLEND_FACTORS = {
    BlendMode.NORMAL: (GL_ONE, GL_ONE_MINUS_SRC_ALPHA),
    BlendMode.ADDITIVE: (GL_ONE, GL_ONE),
    BlendMode.MULTIPLY: (GL_DST_COLOR, GL_ONE_MINUS_SRC_ALPHA),
    BlendMode.SCREEN: (GL_ONE, GL_ONE_MINUS_SRC_COLOR),
}

QUAD_TRIANGLES = ((0, 1, 2), (0, 2, 3))
VERTEX = """
attribute vec2 vertex;
attribute vec2 uv;
uniform vec4 camera;
varying vec2 texcoord;
void main() {
    gl_Position = vec4(vertex * camera.xy + camera.zw, 0.0, 1.0);
    texcoord = uv;
}
"""
FRAGMENT = """
#ifdef GL_ES
precision mediump float;
#endif
uniform sampler2D atlas;
uniform vec4 tint;
varying vec2 texcoord;
void main() {
    gl_FragColor = texture2D(atlas, texcoord) * vec4(tint.rgb * tint.a, tint.a);
}
"""


class GraphicsError(RuntimeError):
    pass


class GpuRenderer:
    def __init__(self):
        self.context = QOpenGLContext()
        self.surface = QOffscreenSurface()
        self.textures: dict[str, QOpenGLTexture] = {}
        self.uvs = {}
        self.framebuffer = None
        self.program = None
        self.vertices = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.indices = QOpenGLBuffer(QOpenGLBuffer.Type.IndexBuffer)
        if not self.context.create():
            raise GraphicsError("Qt 无法创建 OpenGL 上下文")
        self.surface.setFormat(self.context.format())
        self.surface.create()
        if not self.surface.isValid() or not self.context.makeCurrent(self.surface):
            self.surface.destroy()
            raise GraphicsError("Qt 无法启用 OpenGL 离屏表面")
        try:
            self.functions = self.context.functions()
            self.program = QOpenGLShaderProgram()
            if not (
                self.program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERTEX)
                and self.program.addShaderFromSourceCode(
                    QOpenGLShader.ShaderTypeBit.Fragment, FRAGMENT
                )
                and self.program.link()
            ):
                raise GraphicsError("OpenGL 着色器不可用")
            for buffer in (self.vertices, self.indices):
                if not buffer.create():
                    raise GraphicsError("OpenGL 顶点缓冲不可用")
                buffer.setUsagePattern(QOpenGLBuffer.UsagePattern.StreamDraw)
            self.position = self.program.attributeLocation("vertex")
            self.uv = self.program.attributeLocation("uv")
            self.camera = self.program.uniformLocation("camera")
            self.tint = self.program.uniformLocation("tint")
        except Exception:
            self.close()
            raise
        finally:
            self.context.doneCurrent()

    def bind(self, preview: Preview | None) -> None:
        if not self.context.makeCurrent(self.surface):
            raise GraphicsError("OpenGL 上下文已失效")
        try:
            for texture in self.textures.values():
                texture.destroy()
            self.textures.clear()
            if preview is None:
                self.uvs = {}
                self.framebuffer = None
                return
            self.uvs = preview.uvs
            for path, region in preview.textures.items():
                texture = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
                self.textures[path] = texture
                # Upload already premultiplied bytes without Qt unpremultiplying them.
                raw = QImage(region.image)
                raw.reinterpretAsFormat(QImage.Format.Format_RGBA8888)
                texture.setData(raw, QOpenGLTexture.MipMapGeneration.DontGenerateMipMaps)
                if not texture.isStorageAllocated():
                    raise GraphicsError("OpenGL 无法分配 PNG 纹理")
                texture.setMinificationFilter(QOpenGLTexture.Filter.Linear)
                texture.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            if self.functions.glGetError():
                raise GraphicsError("OpenGL 无法上传 PNG 纹理")
        finally:
            self.context.doneCurrent()

    def draw(
        self, pose: Pose, width: int, height: int, transform: QTransform, background: QColor
    ) -> QImage:
        if not self.context.makeCurrent(self.surface):
            raise GraphicsError("OpenGL 上下文已失效")
        try:
            if self.framebuffer is None or (
                self.framebuffer.width(),
                self.framebuffer.height(),
            ) != (width, height):
                self.framebuffer = QOpenGLFramebufferObject(width, height)
            if not self.framebuffer.bind() or not self.program.bind():
                raise GraphicsError("OpenGL 帧缓冲不可用")
            gl = self.functions
            gl.glViewport(0, 0, width, height)
            gl.glClearColor(*background.getRgbF())
            gl.glClear(GL_COLOR_BUFFER_BIT)
            gl.glEnable(GL_BLEND)
            self.program.setUniformValue(
                self.camera,
                2 * transform.m11() / width,
                -2 * transform.m22() / height,
                2 * transform.dx() / width - 1,
                1 - 2 * transform.dy() / height,
            )
            vertices, indices, batches = array("f"), array("I"), []
            for draw in pose.draws:
                attachment = draw.attachment
                triangles = attachment.triangles if isinstance(attachment, Mesh) else QUAD_TRIANGLES
                uvs = self.uvs[id(attachment)]
                start = len(vertices) // 4
                batches.append((draw, len(indices) * 4, len(triangles) * 3))
                for (x, y), (u, v) in zip(draw.points, uvs, strict=True):
                    vertices.extend((x, y, u, v))
                indices.extend(start + index for triangle in triangles for index in triangle)
            self.vertices.bind()
            self.vertices.allocate(vertices.tobytes(), len(vertices) * 4)
            self.indices.bind()
            self.indices.allocate(indices.tobytes(), len(indices) * 4)
            self.program.enableAttributeArray(self.position)
            self.program.enableAttributeArray(self.uv)
            self.program.setAttributeBuffer(self.position, GL_FLOAT, 0, 2, 16)
            self.program.setAttributeBuffer(self.uv, GL_FLOAT, 8, 2, 16)
            blend = None
            for draw, offset, count in batches:
                if blend != draw.blend:
                    blend = draw.blend
                    source, destination = BLEND_FACTORS[blend]
                    alpha = GL_ONE if blend == BlendMode.ADDITIVE else GL_ONE_MINUS_SRC_ALPHA
                    gl.glBlendFuncSeparate(source, destination, GL_ONE, alpha)
                self.program.setUniformValue(self.tint, *draw.color)
                self.textures[draw.attachment.path].bind(0)
                gl.glDrawElements(GL_TRIANGLES, count, GL_UNSIGNED_INT, VoidPtr(offset))
            image = self.framebuffer.toImage()
            if image.isNull() or gl.glGetError():
                raise GraphicsError("OpenGL 绘制失败")
            return image
        finally:
            self.context.doneCurrent()

    def close(self) -> None:
        if self.surface.isValid() and self.context.makeCurrent(self.surface):
            try:
                self.framebuffer = None
                for texture in self.textures.values():
                    texture.destroy()
                self.textures.clear()
                self.uvs = {}
                self.vertices.destroy()
                self.indices.destroy()
                self.program = None
            finally:
                self.context.doneCurrent()
        self.surface.destroy()
