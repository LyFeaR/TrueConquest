# TrueConquest

Aplicativo desktop para Windows que consulta conquistas da Steam, exibe o progresso dos jogos e usa o Gemini para sugerir próximos passos com base em uma captura da tela.

## Recursos

- Biblioteca de jogos da Steam, incluindo jogos instalados detectados nas bibliotecas locais do Steam.
- Progresso e status das conquistas, com ícones e imagens dos jogos quando disponíveis.
- Atalho global configurável (F9 por padrão) para pedir recomendações ao Gemini.
- Overlay semitransparente, sempre visível, arrastável e com posição salva.
- Chaves salvas localmente, criptografadas pelo Windows DPAPI.

> Jogos compartilhados podem ser encontrados pela instalação local, mas a Steam pode não disponibilizar as estatísticas de conquistas do perfil para todos eles.

## Requisitos

- Windows 10 ou superior.
- Python 3.11 ou superior, se executar a partir do código-fonte.
- Uma chave da Steam Web API e o SteamID64 da conta.
- Uma chave da API Gemini.

## Executar a partir do código-fonte

No PowerShell, na pasta do projeto:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python .\guia_conquistas.py
```

Na primeira execução, preencha as credenciais na janela **Configurações**. Elas são gravadas em `%LOCALAPPDATA%\TrueConquest\config.dat` e protegidas com DPAPI para a conta atual do Windows.

## Gerar o executável

Com o PowerShell aberto na pasta do projeto:

```powershell
.\build_exe.ps1
```

O executável será criado em `dist\TrueConquest.exe`. A pasta `dist` é ignorada pelo Git; para distribuir o executável, publique-o como um artefato de uma versão (GitHub Release), em vez de adicioná-lo ao repositório.

## Usar o guia e o overlay

1. Configure as chaves e selecione um jogo.
2. Pressione **F9** (ou o atalho configurado) para capturar a tela e pedir sugestões ao Gemini.
3. O overlay aparece com as recomendações, fica acima das outras janelas e pode ser movido arrastando sua barra de título.
4. Feche o overlay pelo **X**. Pressione o atalho novamente para gerar recomendações atualizadas.

O overlay é ocultado temporariamente durante a captura para não aparecer na imagem enviada à IA.

## Privacidade

- As chaves são armazenadas localmente, criptografadas pelo Windows DPAPI. Isso as protege no computador e na conta do Windows em que foram salvas; não compartilhe o arquivo de configuração.
- A chave Steam é usada nas consultas à Steam Web API.
- Ao pedir recomendações, a captura da tela e os dados das conquistas pendentes são enviados à API Gemini usando a sua chave.
- Consulte as políticas de privacidade e os termos da Steam e do Google Gemini antes de usar esses serviços.

## Testes

```powershell
python -m unittest -v test_guia_conquistas
```

## Licença

Consulte o arquivo `LICENSE` deste repositório.
