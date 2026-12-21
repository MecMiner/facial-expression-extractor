# Contrato de Dados JSON, Mídias e Sincronização — GrimCoach

> **Documento vivo (Versão `1.0.0` — 2026-12-21)**  
> Este documento é a **fonte única de verdade** entre os 3 projetos do ecossistema GrimCoach:
> 1. **Aplicativo Mobile (`grimcoach-apk`)** — React Native / Expo / MediaPipe FACS
> 2. **API Principal (`grimcoach-api`)** — Autenticação, Perfis, Progresso, Loja, Ranking Semanal, Avaliações Clínicas e Manifest de Mídias
> 3. **API de Captação e Curadoria de Mídias (`grimcoach-media-api`)** — Banco de fotos e vídeos de expressões faciais + vídeos tutoriais

---

## 1. Arquitetura Geral e Fluxo Offline-First

```mermaid
flowchart LR
    MEDIA["API de Captação de Mídias\n(Fotos + Vídeos de Expressões)"] -->|"Publica pacotes versionados"| API["API Principal\n(Backend + Banco + CDN)"]
    API -->|"1. Manifest versionado\n2. Download inicial + updates"| APP["App Mobile (grimcoach-apk)\nAsyncStorage + Cache de Mídias"]
    APP -->|"3. Uso 100% offline\n(Pré-teste, Fases, Loja)"| LOCAL["Fila Local de Sync\n(clientEventId idempotente)"]
    LOCAL -->|"4. Sync periódico em lote\nquando houver internet"| API
```

### Princípios de Funcionamento Offline-First
1. **Zero dependência imediata de rede para jogar ou fazer o Pré-teste:** tudo é salvo primeiro localmente (`AsyncStorage` + cache de mídia em disco) com flag `needsSync: true` e enfileirado com `clientEventId` único.
2. **Download inicial + atualização incremental de vídeos e imagens:** ao conectar na internet, o app consulta `GET /api/content/manifest?currentVersion=...`, baixa apenas os arquivos novos ou com `version`/`sha256` alterados, e remove do cache local arquivos marcados como `deprecated: true`.
3. **Sincronização periódica em lote (`POST /api/sync/batch`):** dispara automaticamente quando o app abre online, ao concluir avaliações/sessões, ou quando o `NetInfo` detecta retorno da internet.

---

## 2. Autenticação e Vínculo de Perfis

### `POST /api/auth/login`
**Envio (App → Servidor):**
```json
{
  "email": "responsavel@exemplo.com",
  "password": "********",
  "deviceInfo": {
    "platform": "android",
    "appVersion": "1.0.0",
    "deviceId": "android-uuid-unico"
  }
}
```

**Resposta (Servidor → App):**
```json
{
  "accessToken": "eyJhbGciOiJIUzI1NiIs...",
  "refreshToken": "rt_9f8a7b6c...",
  "expiresInSeconds": 86400,
  "guardian": {
    "id": "guard_001",
    "name": "Maria Silva",
    "email": "responsavel@exemplo.com",
    "role": "parent"
  },
  "linkedProfiles": [
    {
      "id": "child_1734800001",
      "accessCode": "GRIM-4821",
      "name": "Lucas Silva",
      "nickname": "Luquinhas",
      "avatarIcon": "🦁"
    }
  ]
}
```

### `POST /api/profiles/link` (Vincular criança em outro celular via código `GRIM-XXXX`)
```json
{
  "accessCode": "GRIM-4821"
}
```

---

## 3. Perfil do Usuário na Nuvem (`ChildProfileData`)

Estrutura completa salva localmente em `profileStorage.ts` e sincronizada com a nuvem:

```json
{
  "schemaVersion": 1,
  "id": "child_1734800001",
  "guardianId": "guard_001",
  "name": "Lucas Silva",
  "nickname": "Luquinhas",
  "birthDate": "12/05/2018",
  "accessCode": "GRIM-4821",
  "createdAt": "2026-12-21T18:00:00.000Z",
  "updatedAt": "2026-12-21T20:45:00.000Z",
  "lastSyncedAt": "2026-12-21T20:45:05.000Z",
  "needsSync": false,
  "avatarIcon": "🦁",

  "stars": 145,
  "score": 210,
  "weeklyScore": 125,
  "weekKey": "2026-W52",
  "playerLevel": 3,

  "unlockedItemIds": [
    "body_blueA",
    "arm_blueA",
    "leg_blueA",
    "eye_cuteLight",
    "mouth_closedHappy",
    "detail_blueAntennaLarge",
    "body_greenA"
  ],
  "currentConfig": {
    "bodyKey": "greenA",
    "eyeKey": "cuteLight",
    "mouthKey": "closedHappy",
    "armKey": "blueA",
    "legKey": "blueA",
    "detailKey": "blueAntennaLarge"
  },

  "totalSessionsPlayed": 6,
  "playedPhaseIds": [1, 2, 6, 7, 9],
  "phaseStars": {
    "1_nivel1": 3,
    "2_nivel1": 2,
    "6_nivel1": 3,
    "7_nivel1": 3,
    "9_nivel1": 2
  },
  "claimedMissionIds": [
    "mission_pretest",
    "mission_first_game"
  ],
  "hasCustomizedMascot": true,

  "phase10Config": {
    "unlockMinPoints": 500,
    "unlockMinDaysSincePreTest": 14,
    "unlockedByServer": false
  },

  "preTestResult": { "...ver seção 5..." : null },
  "postTestResult": null,
  "sessionHistory": []
}
```

---

## 4. Importação de Conteúdo e Mídias (Servidor → App)

> Tudo que hoje está fixo no APK (`assets/expressoes/`, capas das fases, vídeos tutoriais, vídeos do pré/pós-teste e catálogo da loja) será entregue via **Manifest Versionado** para download inicial + atualizações incrementais em nuvem.

### 4.1 Manifest Global de Conteúdo — `GET /api/content/manifest?currentVersion=1`

```json
{
  "manifestVersion": 4,
  "generatedAt": "2026-12-21T21:00:00.000Z",
  "minSupportedAppVersion": "1.0.0",
  "cdnBaseUrl": "https://cdn.grimcoach.com",

  "packs": {
    "expressionImages": {
      "version": 3,
      "endpoint": "/api/media/expressions?version=3",
      "totalFiles": 112,
      "totalSizeBytes": 8450200
    },
    "assessmentVideos": {
      "version": 2,
      "endpoint": "/api/media/assessment-videos?version=2",
      "totalFiles": 8,
      "totalSizeBytes": 14200000
    },
    "tutorialVideos": {
      "version": 1,
      "endpoint": "/api/media/tutorial-videos?version=1",
      "totalFiles": 10,
      "totalSizeBytes": 19500000
    },
    "phaseCovers": {
      "version": 1,
      "endpoint": "/api/media/phase-covers?version=1",
      "totalFiles": 10,
      "totalSizeBytes": 1800000
    },
    "shopCatalog": {
      "version": 2,
      "endpoint": "/api/shop/catalog?version=2"
    },
    "assessmentProtocol": {
      "version": 2,
      "endpoint": "/api/assessments/protocol?version=2"
    }
  },

  "deprecatedAssetIds": [
    "img_alegria_old_001",
    "vid_pretest_old_002"
  ]
}
```

### 4.2 Banco de Imagens de Expressões — `GET /api/media/expressions`
*(Abastecido pela API de Captação de Imagens)*

> **Nota de padronização:** No app atual, a pasta local usa `'supresa'` por erro de digitação histórico. Na API, padronizar como **`"surpresa"`** (o app fará o mapeamento de compatibilidade).

```json
{
  "packVersion": 3,
  "items": [
    {
      "id": "img_alegria_n1_001",
      "emotion": "alegria",
      "level": "nivel1",
      "intensity": "high",
      "personId": "actor_014",
      "ageGroup": "child",
      "url": "https://cdn.grimcoach.com/expressions/alegria/nivel1/actor_014_v3.webp",
      "thumbnailUrl": "https://cdn.grimcoach.com/expressions/alegria/nivel1/actor_014_v3_thumb.webp",
      "sha256": "a3f5c8d9e1...",
      "sizeBytes": 42180,
      "version": 3,
      "cachePolicy": "preload",
      "active": true,
      "updatedAt": "2026-12-20T14:00:00.000Z"
    }
  ]
}
```
**Emoções válidas (`emotion`):** `"alegria" | "tristeza" | "raiva" | "surpresa" | "medo" | "nojo" | "desprezo" | "neutro"`  
**Níveis válidos (`level`):** `"nivel1" | "nivel2" | "nivel3" | "nivel4"`

### 4.3 Vídeos de Expressões para Pré-teste e Pós-teste — `GET /api/media/assessment-videos`
*(Baixados inicialmente para funcionamento offline e atualizados quando `version`/`sha256` mudar)*

```json
{
  "packVersion": 2,
  "items": [
    {
      "id": "vid_expr_alegria_01",
      "title": "Expressão em Vídeo — Alegria",
      "protocolRole": "both",
      "taskType": "video_identify",
      "targetEmotion": "alegria",
      "facsTarget": "joy",
      "videoUrl": "https://cdn.grimcoach.com/videos/assessment/expr_alegria_01_v2.mp4",
      "posterUrl": "https://cdn.grimcoach.com/videos/assessment/expr_alegria_01_v2.jpg",
      "durationSeconds": 4.5,
      "loop": true,
      "muted": true,
      "resolution": "720p",
      "codec": "h264",
      "sha256": "9b12f0a7c4...",
      "sizeBytes": 1650000,
      "version": 2,
      "cachePolicy": "preload",
      "promptText": "Observe o vídeo! Qual emoção essa pessoa está expressando?",
      "options": ["alegria", "surpresa", "raiva", "tristeza"],
      "expectedAnswer": "alegria",
      "active": true
    },
    {
      "id": "vid_expr_surpresa_imitate_01",
      "title": "Imite o Vídeo — Surpresa",
      "protocolRole": "both",
      "taskType": "video_imitate",
      "targetEmotion": "surpresa",
      "facsTarget": "surprise",
      "facsThreshold": 0.42,
      "requiredHoldMs": 450,
      "videoUrl": "https://cdn.grimcoach.com/videos/assessment/expr_surpresa_01_v2.mp4",
      "posterUrl": "https://cdn.grimcoach.com/videos/assessment/expr_surpresa_01_v2.jpg",
      "durationSeconds": 5.0,
      "loop": true,
      "muted": true,
      "sha256": "5e77a3c1b2...",
      "sizeBytes": 1820000,
      "version": 2,
      "cachePolicy": "preload",
      "promptText": "Veja o vídeo e tente fazer a mesma expressão na câmera!",
      "active": true
    }
  ]
}
```
**Valores de `protocolRole`:** `"pre_test" | "post_test" | "both"`  
**Valores de `taskType`:**
- `"video_identify"` — criança assiste ao vídeo de uma pessoa fazendo a expressão e escolhe qual emoção é.
- `"video_compare"` — criança compara dois clipes/rostos para dizer se são a mesma emoção.
- `"video_imitate"` — criança assiste ao vídeo modelo e reproduz a expressão na câmera com verificação MediaPipe FACS em tempo real.

### 4.4 Vídeos de Ajuda / Tutoriais das Fases — `GET /api/media/tutorial-videos`

```json
{
  "packVersion": 1,
  "items": [
    {
      "id": "tut_phase_6",
      "phaseId": 6,
      "phaseKey": "BlinkMechanic",
      "title": "Como jogar Pisca-Pisca",
      "videoUrl": "https://cdn.grimcoach.com/videos/tutorials/phase_06_v1.mp4",
      "thumbnailUrl": "https://cdn.grimcoach.com/videos/tutorials/phase_06_v1.jpg",
      "durationSeconds": 18,
      "sha256": "c1d2e3f4...",
      "sizeBytes": 2400000,
      "version": 1,
      "cachePolicy": "on_demand",
      "active": true
    }
  ]
}
```

### 4.5 Catálogo da Loja e Peças do Mascote — `GET /api/shop/catalog`

```json
{
  "catalogVersion": 2,
  "items": [
    {
      "id": "body_greenA",
      "name": "Cubo Verde",
      "category": "bodies",
      "partKey": "greenA",
      "price": 20,
      "levelRequired": 2,
      "description": "Corpo quadrado esmeralda.",
      "imageUrl": "https://cdn.grimcoach.com/mascot/body_greenA.png",
      "active": true
    }
  ]
}
```

**Compra de item — `POST /api/profiles/:profileId/purchase`:**
```json
{
  "clientEventId": "evt_buy_99812",
  "itemId": "body_greenA",
  "pricePaid": 20,
  "purchasedAt": "2026-12-21T20:15:00.000Z"
}
```

---

## 5. Pré-teste (1º Acesso) e Pós-teste (Fase 10)

### 5.1 Protocolo Dinâmico vindo do Servidor — `GET /api/assessments/protocol`
Permite que o pesquisador/servidor altere as provas (incluindo fotos e vídeos) sem precisar publicar um novo APK:

```json
{
  "protocolVersion": 2,
  "name": "Protocolo Clínico GrimCoach v2",
  "phase10UnlockRules": {
    "minPoints": 500,
    "minDaysAfterPreTest": 14,
    "minSessionsPlayed": 10
  },
  "steps": [
    { "order": 1, "taskType": "compare", "emotionA": "alegria", "emotionB": "alegria", "imageAId": "img_alegria_n1_001", "imageBId": "img_alegria_n3_004", "areEqual": true },
    { "order": 2, "taskType": "compare", "emotionA": "tristeza", "emotionB": "raiva", "imageAId": "img_tristeza_n2_002", "imageBId": "img_raiva_n2_005", "areEqual": false },
    { "order": 3, "taskType": "identify", "targetEmotion": "tristeza", "imageId": "img_tristeza_n2_003", "options": ["tristeza", "alegria", "raiva", "medo"] },
    { "order": 4, "taskType": "impostor", "dominantEmotion": "alegria", "impostorEmotion": "raiva", "cardImageIds": ["img_alegria_n1_001", "img_alegria_n2_002", "img_alegria_n4_003", "img_raiva_n3_001"] },
    { "order": 5, "taskType": "video_identify", "videoAssetId": "vid_expr_alegria_01" },
    { "order": 6, "taskType": "video_imitate", "videoAssetId": "vid_expr_surpresa_imitate_01" },
    { "order": 7, "taskType": "camera_imitate", "facsTarget": "joy", "threshold": 0.48, "holdMs": 450, "timeoutSeconds": 25 }
  ]
}
```

### 5.2 Resultado Clínico Enviado pelo App — `POST /api/profiles/:profileId/assessments`

```json
{
  "clientEventId": "evt_assess_pre_001",
  "profileId": "child_1734800001",
  "protocolVersion": 2,
  "mode": "pre_test",
  "startedAt": "2026-12-21T20:10:00.000Z",
  "finishedAt": "2026-12-21T20:13:42.000Z",
  "totalDurationSeconds": 222,

  "recognitionHits": 6,
  "recognitionTotal": 7,
  "recognitionAccuracyPct": 86,
  "avgRecognitionTimeMs": 2840,

  "productionHits": 3,
  "productionTotal": 4,
  "productionAccuracyPct": 75,
  "avgProductionTimeMs": 5120,

  "overallAccuracyPct": 82,

  "recognitionTrials": [
    {
      "trialNumber": 1,
      "taskType": "compare",
      "assetIds": ["img_alegria_n1_001", "img_alegria_n3_004"],
      "targetEmotion": "equal",
      "selectedEmotion": "equal",
      "options": ["equal", "different"],
      "isCorrect": true,
      "reactionTimeMs": 2150
    },
    {
      "trialNumber": 3,
      "taskType": "identify",
      "assetIds": ["img_tristeza_n2_003"],
      "targetEmotion": "tristeza",
      "selectedEmotion": "tristeza",
      "options": ["tristeza", "alegria", "raiva", "medo"],
      "isCorrect": true,
      "reactionTimeMs": 3100
    },
    {
      "trialNumber": 6,
      "taskType": "impostor",
      "assetIds": ["img_alegria_n1_001", "img_alegria_n2_002", "img_alegria_n4_003", "img_raiva_n3_001"],
      "targetEmotion": "raiva",
      "selectedEmotion": "raiva",
      "options": ["alegria", "alegria", "alegria", "raiva"],
      "isCorrect": true,
      "reactionTimeMs": 3420
    },
    {
      "trialNumber": 8,
      "taskType": "video_identify",
      "videoAssetId": "vid_expr_alegria_01",
      "videoReplaysCount": 1,
      "targetEmotion": "alegria",
      "selectedEmotion": "alegria",
      "options": ["alegria", "surpresa", "raiva", "tristeza"],
      "isCorrect": true,
      "reactionTimeMs": 4200
    }
  ],

  "productionTrials": [
    {
      "trialNumber": 1,
      "taskType": "camera_imitate",
      "videoAssetId": null,
      "targetEmotion": "joy",
      "success": true,
      "skipped": false,
      "reactionTimeMs": 3850,
      "peakConfidence": 0.78
    },
    {
      "trialNumber": 2,
      "taskType": "video_imitate",
      "videoAssetId": "vid_expr_surpresa_imitate_01",
      "targetEmotion": "surprise",
      "success": true,
      "skipped": false,
      "reactionTimeMs": 4410,
      "peakConfidence": 0.61
    }
  ]
}
```

---

## 6. Telemetria das Sessões das Fases 1 a 9

### `POST /api/profiles/:profileId/sessions` (Envelope Padronizado)

```json
{
  "clientEventId": "evt_sess_1734812345",
  "profileId": "child_1734800001",
  "phaseId": 9,
  "phaseKey": "ImitateExpression",
  "level": "nivel2",
  "devicePlatform": "android",
  "startedAt": "2026-12-21T20:25:00.000Z",
  "finishedAt": "2026-12-21T20:26:37.000Z",
  "totalTimeSeconds": 97,
  "totalHits": 5,
  "totalErrors": 0,
  "accuracyPercentage": 100,
  "averageReactionTimeSeconds": 11.2,
  "pointsEarned": 25,
  "starsEarned": 15,
  "starsRating": 3,
  "rounds": []
}
```

### Formatos do array `rounds` por Fase

| Fases | `phaseKey` | Campos de cada item em `rounds` |
|---|---|---|
| **Fase 1** | `CompareExpressions` | `{ round, emotion1, emotion2, wasEqual, userChoice, isCorrect, reactionTimeSeconds }` |
| **Fase 2** | `SelectExpression` | `{ round, targetEmotion, selectedEmotion, optionsDisplayed, isCorrect, reactionTimeSeconds }` |
| **Fase 3** | `ConnectExpressions` | `{ round, emotionsInRound, pairsMade: [{ leftEmotion, rightEmotion, isCorrect }], hitsInRound, errorsInRound, timeTakenSeconds }` |
| **Fase 4** | `FindImpostor` | `{ round, dominantEmotion, impostorEmotion, totalCards, triesCount, pointsEarnedInRound, isCompletedSuccessfully, reactionTimeSeconds }` |
| **Fase 5** | `MemoryGame` | `{ round, totalPairs, totalTries, matchedPairsCount, timeTakenSeconds }` |
| **Fase 6** | `BlinkMechanic` | `{ roundNumber, commandType: "both"\|"left"\|"right", targetReps, completedReps, startedAt, completedAt, durationSeconds, success }` |
| **Fase 7** | `SmileMechanic` | `{ roundNumber, peakSmileConfidence, requiredThreshold, startedAt, completedAt, durationSeconds, success }` |
| **Fase 8** | `SimonSaysMechanic` | `{ roundNumber, commandType, achievedConfidence, startedAt, completedAt, durationSeconds, success }` |
| **Fase 9** | `ImitateExpression` | `{ roundNumber, targetEmotion, achievedConfidence, startedAt, completedAt, durationSeconds, success }` |

---

## 7. Ranking Semanal (já preparado em `src/services/rankingApi.ts`)

### `GET /api/ranking/weekly?weekKey=2026-W52&profileId=child_1734800001`
**Resposta esperada pelo App:**
```json
{
  "weekKey": "2026-W52",
  "weekLabel": "Semana 52",
  "source": "server",
  "updatedAt": "2026-12-21T21:00:00.000Z",
  "entries": [
    {
      "profileId": "child_999",
      "position": 1,
      "name": "Léo Aventureiro",
      "avatarIcon": "🦁",
      "weeklyPoints": 240,
      "playerLevel": 4,
      "isCurrentUser": false
    },
    {
      "profileId": "child_1734800001",
      "position": 2,
      "name": "Luquinhas",
      "avatarIcon": "🦁",
      "weeklyPoints": 185,
      "playerLevel": 3,
      "isCurrentUser": true
    }
  ]
}
```

### `POST /api/ranking/weekly/score`
```json
{
  "profileId": "child_1734800001",
  "accessCode": "GRIM-4821",
  "nickname": "Luquinhas",
  "avatarIcon": "🦁",
  "weeklyScore": 185,
  "totalScore": 320,
  "playerLevel": 4,
  "weekKey": "2026-W52"
}
```

---

## 8. Sincronização Periódica em Lote (Offline → Nuvem)

### `POST /api/sync/batch`
Permite que o app acumule dados offline durante dias (incluindo Pré-teste, sessões, compras, missões e edição do mascote) e envie tudo em uma única requisição segura e idempotente quando houver internet:

**Envio (App → Servidor):**
```json
{
  "deviceId": "android-uuid-unico",
  "syncedAtClient": "2026-12-21T21:05:00.000Z",
  "profileId": "child_1734800001",
  "events": [
    {
      "clientEventId": "evt_assess_pre_001",
      "type": "ASSESSMENT_COMPLETED",
      "occurredAt": "2026-12-21T20:13:42.000Z",
      "payload": { "...ClinicalAssessmentResult..." : true }
    },
    {
      "clientEventId": "evt_sess_1734812345",
      "type": "PHASE_SESSION_COMPLETED",
      "occurredAt": "2026-12-21T20:26:37.000Z",
      "payload": { "...SessionPayload..." : true }
    },
    {
      "clientEventId": "evt_buy_99812",
      "type": "SHOP_PURCHASE",
      "occurredAt": "2026-12-21T20:28:10.000Z",
      "payload": { "itemId": "body_greenA", "pricePaid": 20 }
    },
    {
      "clientEventId": "evt_mission_001",
      "type": "MISSION_CLAIMED",
      "occurredAt": "2026-12-21T20:29:00.000Z",
      "payload": { "missionId": "mission_pretest", "rewardStars": 20 }
    },
    {
      "clientEventId": "evt_mascot_002",
      "type": "MASCOT_UPDATED",
      "occurredAt": "2026-12-21T20:30:00.000Z",
      "payload": { "currentConfig": { "bodyKey": "greenA" } }
    }
  ]
}
```

**Resposta (Servidor → App):**
```json
{
  "processedEventIds": [
    "evt_assess_pre_001",
    "evt_sess_1734812345",
    "evt_buy_99812",
    "evt_mission_001",
    "evt_mascot_002"
  ],
  "duplicateEventIds": [],
  "rejectedEvents": [],
  "serverProfileSnapshot": {
    "stars": 145,
    "score": 210,
    "weeklyScore": 125,
    "playerLevel": 3,
    "unlockedItemIds": ["body_blueA", "body_greenA"],
    "phase10UnlockedByServer": false
  },
  "latestManifestVersion": 4,
  "serverTime": "2026-12-21T21:05:01.000Z"
}
```

---

## 9. Contrato da API de Captação de Imagens/Vídeos → API Principal

Para a 3ª aplicação (API/portal de captação de imagens e vídeos de voluntários/participantes):

```json
{
  "captureId": "cap_20261221_0042",
  "mediaType": "image",
  "emotionLabel": "alegria",
  "difficultyLevel": "nivel2",
  "consentSigned": true,
  "participantCode": "VOL-042",
  "participantAgeGroup": "child",
  "fileUrl": "https://storage.grimcoach.com/raw/cap_20261221_0042.webp",
  "mimeType": "image/webp",
  "sha256": "f4e3d2c1...",
  "facsValidation": {
    "validatedByMediaPipe": true,
    "dominantEmotion": "joy",
    "confidence": 0.87
  },
  "reviewStatus": "approved",
  "targetUsage": ["game_phases", "assessment"],
  "createdAt": "2026-12-21T19:00:00.000Z"
}
```

---

## 10. Histórico de Versões do Contrato

| Versão | Data | Alterações |
|---|---|---|
| `1.0.0` | 2026-12-21 | Versão inicial com contratos de Auth, Perfil, Manifest de Mídias (imagens + vídeos de pré/pós-teste + tutoriais), Pré/Pós-teste clínico, Telemetria Fases 1–9, Loja, Ranking Semanal, Sync em lote offline-first e API de Captação de Mídias. |
