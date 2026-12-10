# TrueConquest

[Português](#-português) | [English](#-english)

---

## 🇧🇷 Português

Aplicativo desktop para Windows que consulta conquistas da Steam, exibe o progresso dos jogos e usa o Gemini para sugerir próximos passos com base em uma captura da tela.

### Nota de lançamento — 10 de dezembro de 2026

Esta atualização adiciona filtros e melhorias de estabilidade e usabilidade:

- Filtre jogos por instalação e jogos da Família; pesquise e ordene por nome, tempo jogado e conclusão.
- Filtre conquistas pendentes ou concluídas, pesquise por nome e escolha a ordenação.
- Ajustes visuais nos controles de filtro para combinar com o tema do aplicativo.
- Redimensionamento mais fluido e estável, com o botão de análise e o puxador de redimensionamento visíveis no tamanho mínimo da janela.
- Correções para manter o aplicativo acessível pela barra de tarefas e encerrar corretamente ao fechar a janela.

### Recursos

- Biblioteca de jogos da Steam, incluindo jogos instalados detectados nas bibliotecas locais do Steam.
- Filtros da biblioteca por instalação e jogos da Família, com ordenação por nome, tempo jogado e conclusão (a porcentagem fica disponível após consultar o jogo).
- Progresso e status das conquistas, com ícones e imagens dos jogos quando disponíveis.
- Filtros de conquistas por pendentes/desbloqueadas, busca por nome e ordenação.
- Atalho global configurável (F9 por padrão) para pedir recomendações ao Gemini.
- Overlay semitransparente, móvel e redimensionável, com posição e tamanho salvos e controle de transparência pela engrenagem.
- Borda RGB animada enquanto o Gemini analisa a tela.
- Interface principal e overlay usam a mesma paleta e identidade visual, com janela sem bordas, cartões e controles arredondados e barras em gradiente que ficam mais intensas conforme a conclusão avança.
- A janela principal permanece acessível pela barra de tarefas do Windows, mesmo sem bordas.
- Chaves salvas localmente, criptografadas pelo Windows DPAPI.

> Jogos compartilhados podem ser encontrados pela instalação local, mas a Steam pode não disponibilizar as estatísticas de conquistas do perfil para todos eles.

### Requisitos

- Windows 10 ou superior.
- Python 3.11 ou superior, se executar a partir do código-fonte.
- Uma chave da Steam Web API e o SteamID64 da conta.
- Uma chave da API Gemini.

### Executar a partir do código-fonte

No PowerShell, na pasta do projeto:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python .\guia_conquistas.py
```

Na primeira execução, preencha as credenciais na janela **Configurações**. Elas são gravadas em `%LOCALAPPDATA%\TrueConquest\config.dat` e protegidas com DPAPI para a conta atual do Windows.

### Gerar o executável

Com o PowerShell aberto na pasta do projeto:

```powershell
.\build_exe.ps1
```

O executável será criado em `dist\TrueConquest.exe`. A pasta `dist` é ignorada pelo Git; para distribuir o executável, publique-o como um artefato de uma versão (GitHub Release), em vez de adicioná-lo ao repositório.

### Usar o guia e o overlay

1. Configure as chaves e selecione um jogo.
2. Pressione **F9** (ou o atalho configurado) para capturar a tela e pedir sugestões ao Gemini.
3. Arraste a barra superior para mover a janela principal; use o puxador no canto inferior direito para redimensioná-la (mínimo de 1000 x 740).
4. Ao carregar um jogo, o overlay mostra conquistas pendentes. A Steam não fornece progresso parcial para a maioria das conquistas; antes da análise, a lista não representa uma ordem de proximidade.
5. Pressione **F9** para a IA avaliar a captura e ordenar até três sugestões. Enquanto ela processa, uma faixa RGB percorre a borda do overlay.
6. Mova o painel pelo cabeçalho e redimensione pelo puxador no canto inferior direito. A posição e as dimensões ficam salvas.
7. Feche o overlay pelo **X**. Pressione o atalho novamente para atualizar as recomendações.

Use a engrenagem do overlay para ajustar a transparência entre 40% e 100%; o valor é salvo junto às configurações.

O overlay é ocultado temporariamente durante a captura para não aparecer na imagem enviada à IA. A sobreposição funciona melhor com o jogo em modo janela ou janela sem bordas; jogos em tela cheia exclusiva podem ficar acima de outras janelas.

### Privacidade

- As chaves são armazenadas localmente, criptografadas pelo Windows DPAPI. Isso as protege no computador e na conta do Windows em que foram salvas; não compartilhe o arquivo de configuração.
- A chave Steam é usada nas consultas à Steam Web API.
- Ao pedir recomendações, a captura da tela e os dados das conquistas pendentes são enviados à API Gemini usando a sua chave.
- Consulte as políticas de privacidade e os termos da Steam e do Google Gemini antes de usar esses serviços.

### Testes

```powershell
python -m unittest -v test_guia_conquistas
```

### Licença

Consulte o arquivo `LICENSE` deste repositório.

---

## 🇺🇸 English

Windows desktop application that fetches Steam achievements, displays game progress, and uses Gemini to suggest next steps based on a screenshot.

### Release notes — December 10, 2026

This update adds filters and improves stability and usability:

- Filter games by installation status and Family games; search and sort by name, playtime, and completion.
- Filter pending or completed achievements, search by name, and choose the sort order.
- Refined filter controls to match the application's visual theme.
- Smoother, more stable resizing, with the analysis button and resize handle visible at the minimum window size.
- Fixes to keep the app accessible from the Windows taskbar and ensure it exits when its window is closed.

### Features

- Steam game library, including installed games detected in local Steam libraries.
- Library filters for installed, uninstalled and Family games, plus sorting by name, playtime and completion (completion is available after loading a game's stats).
- Achievement progress and status, with game icons and images when available.
- Achievement filters for pending/unlocked status, name search and sorting.
- Configurable global hotkey (F9 by default) to request recommendations from Gemini.
- Semi-transparent, draggable and resizable overlay with saved position and size.
- Adjustable overlay transparency from its settings gear.
- Animated RGB border while Gemini analyzes the screen.
- Main window and overlay share the same visual style, with a borderless window, rounded cards and controls, and progress bars that gain color intensity as completion increases.
- The main window remains available from the Windows taskbar despite being borderless.
- API keys stored locally and encrypted via Windows DPAPI.

> Shared games can be detected via local installation, though Steam may not provide profile achievement statistics for all of them.

### Requirements

- Windows 10 or later.
- Python 3.11 or later, if running from source.
- A Steam Web API key and your account's SteamID64.
- A Gemini API key.

### Run from source

In PowerShell, inside the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python .\guia_conquistas.py
```

On the first run, enter your credentials in the **Settings** window. They are saved to `%LOCALAPPDATA%\TrueConquest\config.dat` and protected with DPAPI for the current Windows user account.

### Build the executable

With PowerShell open in the project folder:

```powershell
.\build_exe.ps1
```

The executable will be created at `dist\TrueConquest.exe`. The `dist` folder is ignored by Git; to distribute the executable, publish it as a release asset (GitHub Release) rather than committing it to the repository.

### Using the guide and overlay

1. Configure your keys and select a game.
2. Press **F9** (or your configured hotkey) to capture the screen and request suggestions from Gemini.
3. Drag the main window's top bar to move it; use the handle in the lower-right corner to resize it (minimum size: 1000 x 740).
4. Once a game loads, the overlay shows pending achievements. Steam does not provide partial progress for most achievements, so this initial list is not ranked by closeness.
5. Press **F9** to have the AI analyze the screenshot and order up to three suggestions. A moving RGB accent appears around the overlay while it processes.
6. Move the panel by dragging its top bar and resize it with the handle in the lower-right corner. Position and size are saved.
7. Close the overlay using the **X** button. Press the hotkey again to refresh recommendations.

Use the overlay gear to set transparency from 40% to 100%; the value is saved with the app settings.

The overlay is temporarily hidden during screen capture so it does not appear in the image sent to the AI. It works best with the game in windowed or borderless-windowed mode; exclusive fullscreen games may appear above other windows.

### Privacy

- Keys are stored locally and encrypted with Windows DPAPI. This protects them on the computer and Windows account where they were saved; do not share the configuration file.
- The Steam key is used for queries to the Steam Web API.
- When requesting recommendations, the screenshot and pending achievement data are sent to the Gemini API using your key.
- Review the privacy policies and terms of service for Steam and Google Gemini before using these services.

### Tests

```powershell
python -m unittest -v test_guia_conquistas
```

### License

See the `LICENSE` file in this repository.
