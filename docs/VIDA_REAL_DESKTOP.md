# Vida Real no Windows

Use o mesmo Python do Jarvis para instalar as dependências. Execute os comandos na raiz do repositório com o ambiente do desktop ativado.

```powershell
python -m pip install -r requirements.txt -r requirements-reactor-3d.txt -r requirements-real-life-pc.txt
python -m actions.real_life_assets
```

O segundo comando baixa pesos públicos do YOLOv4-tiny e verifica os hashes. Os modos da câmera procuram os arquivos em `../CACHE/vida-real-assets`. Mantenha os pesos preparados para usar o detector offline. O modelo de mãos e o classificador das 15 letras estáticas de Libras ficam em `assets/`.

Abra **Vida Real** no painel do desktop. A mesma janela alterna entre visão, veículos, desenho, cordas, Libras e tradução. Para escolher outra câmera, taxa de inferência ou modelo de tradução, copie `config/real_life.example.json` para `config/real_life.json`. O Windows precisa ter instalado o idioma de OCR. A tradução usa o Ollama em `127.0.0.1:11434` e requer o modelo definido na configuração. O cliente envia o texto reconhecido diretamente ao processo local e recusa redirecionamentos.

### Controles do iPhone

Com o receptor compatível instalado e emparelhado, o desktop pode solicitar brilho, volume e lanterna. O serviço do receptor fornece sua porta e seu token administrativo em `config/iphone-voice-relay.json`. Esse arquivo é local e varia por instalação. O cliente conecta exclusivamente a `127.0.0.1`. A preparação do serviço e do atalho depende do pacote iPhone usado pelo operador. Os controles do Phone Link continuam disponíveis para instalações sem esse receptor.

### Entrada externa de quadros

Integrações Python podem iniciar `RealLifeEngine.start(external=True)` e associar uma instância de `RealLifeFrameGateway`. Use um token aleatório de pelo menos 32 caracteres, por exemplo com `secrets.token_urlsafe(32)`. O gateway inicia em loopback por padrão. As rotas de quadros e comandos exigem o token Bearer. Para testar com outro aparelho, o operador pode escolher explicitamente um IP privado de sua interface em uma rede confiável. Nessa modalidade HTTP os quadros e o token trafegam sem TLS. Feche o gateway e o motor ao terminar.

### Integrações opcionais

O domínio `tuya` aceita ligar, desligar e consultar a lâmpada cadastrada pelo operador. Instale `tinytuya==1.20.0` e `tuya-device-sharing-sdk==0.2.15` para usar os respectivos transportes. `JARVIS_TUYA_CONFIG` aponta para o cadastro privado existente que associa a lâmpada a seus identificadores e funções autorizados. O cadastro, o pareamento da conta e segredos de rede ficam fora da distribuição. O domínio Google Home mantém seu fluxo próprio.

Para escolher um player Spotify preferido, configure `JARVIS_SPOTIFY_DEVICE` com seu nome. `JARVIS_SPOTIFY_PREFER_LOCAL=1` permite usar o nome deste PC. A voz alternativa do Fish Audio é opcional e usa o ID definido pelo operador em `JARVIS_FISH_BACKUP_VOICE_ID`.
