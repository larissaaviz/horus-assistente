import os
import struct
from fastapi import FastAPI, File, Response, UploadFile
from fastapi.responses import JSONResponse
import edge_tts
from google import genai
from google.genai import types
import miniaudio

app = FastAPI()

# Inicializa o cliente do Gemini
client = genai.Client()

# Armazena o último áudio PCM (16-bit signed mono 16000 Hz) gerado em /process
LAST_PCM_BYTES: bytes = b""


@app.api_route("/", methods=["GET", "HEAD"])
def home():
    return {"status": "online"}


@app.get("/ultimo-audio.pcm")
def get_last_pcm_audio():
    if not LAST_PCM_BYTES:
        return JSONResponse(
            status_code=404,
            content={"detail": "Nenhum audio PCM disponivel ainda."},
        )

    return Response(
        content=LAST_PCM_BYTES,
        media_type="application/octet-stream",
        headers={
            "X-Audio-Format": "pcm_s16le",
            "X-Sample-Rate": "16000",
            "X-Channels": "1",
            "Content-Disposition": 'inline; filename="ultimo-audio.pcm"',
            "Cache-Control": "no-store",
        },
    )


def mp3_bytes_to_pcm16_mono_16k(mp3_bytes: bytes) -> bytes:
    """Converte bytes MP3 para PCM 16-bit signed mono a 16000 Hz (raw)."""
    decoded = miniaudio.decode(
        mp3_bytes,
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=1,
        sample_rate=16000,
    )
    return bytes(decoded.samples)


def raw_pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Embala PCM 16-bit signed raw em um cabeçalho WAV válido para o Gemini."""
    bits_per_sample = 16
    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    data_size = len(pcm_bytes)
    riff_size = 36 + data_size

    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return header + pcm_bytes


def guess_audio_part(audio_bytes: bytes, content_type: str | None) -> types.Part | None:
    """Monta a parte de áudio com mime_type adequado ou converte PCM raw para WAV."""
    if not audio_bytes or len(audio_bytes) < 64:
        return None

    # Se vier um arquivo WAV (RIFF....WAVE)
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav")

    # Se vier MP3 (ID3 ou frame sync 0xFF 0xFB / 0xFF 0xF3 / 0xFF 0xF2)
    if audio_bytes[:3] == b"ID3" or (
        len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0
    ):
        return types.Part.from_bytes(data=audio_bytes, mime_type="audio/mp3")

    # Se vier formato 3GP/MP4 com box 'ftyp'
    if len(audio_bytes) >= 8 and audio_bytes[4:8] == b"ftyp":
        mime = content_type if (content_type and content_type.startswith("audio/")) else "audio/3gpp"
        return types.Part.from_bytes(data=audio_bytes, mime_type=mime)

    # Se não tiver cabeçalho de container e tiver tamanho par, trata como PCM 16-bit 16kHz mono -> WAV
    if len(audio_bytes) % 2 == 0:
        wav_bytes = raw_pcm16_to_wav_bytes(audio_bytes, sample_rate=16000, channels=1)
        return types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")

    return None


@app.post("/process")
async def processar_dados(
    audio: UploadFile = File(...), image: UploadFile = File(None)
):
    global LAST_PCM_BYTES

    try:
        audio_bytes = await audio.read()
        image_bytes = await image.read() if image else b""

        print(
            f"[PROCESS] Recebido audio={len(audio_bytes)} bytes "
            f"(ct={audio.content_type}), image={len(image_bytes)} bytes"
        )

        contents: list = []

        audio_part = guess_audio_part(audio_bytes, audio.content_type)
        if audio_part is not None:
            contents.append(audio_part)
        else:
            print("[AVISO] Audio vazio ou sem formato valido; seguindo apenas com imagem/contexto.")

        if image_bytes and len(image_bytes) > 100 and image_bytes[:2] == b"\xff\xd8":
            contents.append(
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type="image/jpeg",
                )
            )
        elif image_bytes and len(image_bytes) > 100:
            contents.append(
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type="image/jpeg",
                )
            )

        contents.append(
            "Responda de forma concisa, clara e direta em português como o assistente "
            "Hórus, ajudando a sua criadora com base no que foi ouvido e visto."
        )

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=contents,
        )

        texto_resposta = (response.text or "").strip() or "Sem resposta no momento."

    except Exception as e:
        texto_resposta = (
            "Desculpa, criadora, ocorreu um erro ao processar os dados no servidor."
        )
        print(f"Erro detalhado: {e}")

    output_audio_path = "resposta_horus.mp3"
    voice = "pt-BR-AntonioNeural"
    communicate = edge_tts.Communicate(texto_resposta, voice)
    await communicate.save(output_audio_path)

    with open(output_audio_path, "rb") as f:
        mp3_bytes = f.read()

    pcm_bytes = mp3_bytes_to_pcm16_mono_16k(mp3_bytes)
    LAST_PCM_BYTES = pcm_bytes

    return Response(
        content=pcm_bytes,
        media_type="application/octet-stream",
        headers={
            "X-Audio-Format": "pcm_s16le",
            "X-Sample-Rate": "16000",
            "X-Channels": "1",
        },
    )
