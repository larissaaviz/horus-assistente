import os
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


@app.post("/process")
async def processar_dados(
    audio: UploadFile = File(...), image: UploadFile = File(None)
):
    global LAST_PCM_BYTES

    try:
        audio_bytes = await audio.read()

        contents = [
            types.Part.from_bytes(
                data=audio_bytes,
                mime_type="audio/3gp",
            )
        ]

        if image:
            image_bytes = await image.read()
            if len(image_bytes) > 100:
                contents.append(
                    types.Part.from_bytes(
                        data=image_bytes,
                        mime_type="image/jpeg",
                    )
                )

        contents.append(
            "Responde de forma concisa e direta em português como o assistente"
            " Hórus, ajudando a tua criadora com base no que ouviste."
        )

        response = client.models.generate_content(
            model="gemini-3.8-flash", contents=contents
        )

        texto_resposta = response.text or "Sem resposta no momento."

    except Exception as e:
        texto_resposta = (
            "Desculpa, criadora, ocorreu um erro ao processar os dados no"
            " servidor."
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
