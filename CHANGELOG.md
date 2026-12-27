# Changelog

## [3.0.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v2.0.0...v3.0.0) (2026-12-27)


### ⚠ BREAKING CHANGES

* unify MCP Gateway and AI Gateway in LightNow Proxy 2.0.0 ([#126](https://github.com/lightnow-ai/lightnow-proxy/issues/126))

### Features

* **#15:** report update status ([89f3289](https://github.com/lightnow-ai/lightnow-proxy/commit/89f32898aece5f5040d1895b54f68c5cd42b292c))
* **#19:** capture sanitized runtime tool arguments ([ccbe870](https://github.com/lightnow-ai/lightnow-proxy/commit/ccbe870b23ccafb5468bde320096296773960302))
* **#1:** Prepare official MCP registry listing ([c32c16e](https://github.com/lightnow-ai/lightnow-proxy/commit/c32c16e7ef7a85baf5fa3eeca52c82fd8e2ad017))
* **#5:** resolve Vault bindings locally ([bcbb7b9](https://github.com/lightnow-ai/lightnow-proxy/commit/bcbb7b9e330fc73af861937b2e3ccc3a8fb01687))
* **#6:** bind proxy connections to named sessions ([ef20735](https://github.com/lightnow-ai/lightnow-proxy/commit/ef20735036676049df3bf30be5440081401d1c40))
* **#8:** device control plane ([b1c6b49](https://github.com/lightnow-ai/lightnow-proxy/commit/b1c6b49d8fac86202d0c83e2d85a65b259b88ccf))
* **auth:** support connector private key authentication ([67e5140](https://github.com/lightnow-ai/lightnow-proxy/commit/67e51408a24e511688ecca86f9709d9efcc707ca))
* bind proxy connections to named sessions ([25f8785](https://github.com/lightnow-ai/lightnow-proxy/commit/25f8785a711d47cc013086ba7c69722b300059fe))
* **devices:** report local proxy presence ([fa85d44](https://github.com/lightnow-ai/lightnow-proxy/commit/fa85d44f89a7ae813a8cf5010a04d184b1ebbfc7))
* **discovery:** prepare opt-in sanitized setup contributions ([a4acecf](https://github.com/lightnow-ai/lightnow-proxy/commit/a4acecf54ec2ff11ae3726b53305735bd42c72d9))
* enforce managed connection runtime and scoped evidence ([074c2ea](https://github.com/lightnow-ai/lightnow-proxy/commit/074c2eac9a3011fc9397f45d477bb34f69e51b02))
* **oauth:** execute durable Vault token-pair operations ([2bc7d75](https://github.com/lightnow-ai/lightnow-proxy/commit/2bc7d75c8ebad1c8226b41433f6dc175a9d98c52))
* **oauth:** execute durable Vault token-pair operations ([c45d2a0](https://github.com/lightnow-ai/lightnow-proxy/commit/c45d2a076bacaa78063121540c3b31e908669dc3))
* **oauth:** execute durable Vault token-pair operations ([#86](https://github.com/lightnow-ai/lightnow-proxy/issues/86)) ([2bc7d75](https://github.com/lightnow-ai/lightnow-proxy/commit/2bc7d75c8ebad1c8226b41433f6dc175a9d98c52))
* **protocol:** support MCP 2026 dual-era routing ([#23](https://github.com/lightnow-ai/lightnow-proxy/issues/23)) ([08cd527](https://github.com/lightnow-ai/lightnow-proxy/commit/08cd52713feca4a2d6251aefb8cbbeebd3cd5103))
* **registry:** present Proxy as secure MCP gateway ([#21](https://github.com/lightnow-ai/lightnow-proxy/issues/21)) ([b431798](https://github.com/lightnow-ai/lightnow-proxy/commit/b431798b71a9b8fcf77aa8dc285fd9cb78fd1ec6))
* report proxy health failure details ([d078020](https://github.com/lightnow-ai/lightnow-proxy/commit/d078020416abeecbf470f4ee41dd798fcf76c97b))
* report update status ([6577e29](https://github.com/lightnow-ai/lightnow-proxy/commit/6577e2909c252bbd4eb1000649ce1043a85f379e))
* **runtime:** materialize managed profile files ([#49](https://github.com/lightnow-ai/lightnow-proxy/issues/49)) ([c8fcbe9](https://github.com/lightnow-ai/lightnow-proxy/commit/c8fcbe9eb1ecf25f5b2576c80a3d39f63aac0ee5))
* **secrets:** execute deadline-bound private Vault claims ([63480cc](https://github.com/lightnow-ai/lightnow-proxy/commit/63480cc8367f0ab3fcfb32bea543fe12e77a8d69))
* **secrets:** resolve Vault bindings locally ([1e78135](https://github.com/lightnow-ai/lightnow-proxy/commit/1e78135ecb1b889f76507eca878b30b5fa3fdcad))
* **secrets:** run durable private Vault workers and versioned readers ([a6eea50](https://github.com/lightnow-ai/lightnow-proxy/commit/a6eea50fc48a7048853ca18a94b1472e51c99de3))
* **secrets:** run durable private Vault workers and versioned readers ([#85](https://github.com/lightnow-ai/lightnow-proxy/issues/85)) ([a6eea50](https://github.com/lightnow-ai/lightnow-proxy/commit/a6eea50fc48a7048853ca18a94b1472e51c99de3))
* **secrets:** run durable private Vault workers with versioned readers ([4643a24](https://github.com/lightnow-ai/lightnow-proxy/commit/4643a24c3174e5787bb7b661d5cb90eab50e3fb7))
* **telemetry:** capture tool arguments ([437aa1c](https://github.com/lightnow-ai/lightnow-proxy/commit/437aa1c7e6542cb3233706879b4441e2d9e463f6))
* unify MCP Gateway and AI Gateway in LightNow Proxy 2.0.0 ([#126](https://github.com/lightnow-ai/lightnow-proxy/issues/126)) ([3e619c0](https://github.com/lightnow-ai/lightnow-proxy/commit/3e619c0dbae238e269ae1a09a496c0fe1d864c2c))


### Bug Fixes

* **#11:** use resolved profile client configuration ([cb43612](https://github.com/lightnow-ai/lightnow-proxy/commit/cb436122a34e5a0bcf1234f58f5aa81640d014a9))
* **#13:** clear runtime diagnostics ([3751a62](https://github.com/lightnow-ai/lightnow-proxy/commit/3751a62050dfee7fffcf943bfce4c9487c9c269a))
* **#18:** leaked CLI session lock during concurrent token refresh ([20008e5](https://github.com/lightnow-ai/lightnow-proxy/commit/20008e5d45e9527882b9bfaf7566bf29f360f7df))
* acquire session lock asynchronously ([1222eb7](https://github.com/lightnow-ai/lightnow-proxy/commit/1222eb7db0a884e77cf8e95fe8fcca4e26737e15))
* **auth:** make session lock cleanup cancellation-safe ([c0d9596](https://github.com/lightnow-ai/lightnow-proxy/commit/c0d95962d932f76509520446e90962ed614ac20f))
* **auth:** prevent leaked CLI session refresh locks ([3ddafc3](https://github.com/lightnow-ai/lightnow-proxy/commit/3ddafc349e8a7b007a6c4fe6e11f8a2d913fb4b3))
* **auth:** renew machine tokens before expiry and after rotation ([8e20d77](https://github.com/lightnow-ai/lightnow-proxy/commit/8e20d778c5283a149c3796a7726f9ec8cdff1a06))
* **ci:** archive native checkout parent provenance ([5079007](https://github.com/lightnow-ai/lightnow-proxy/commit/50790075e9d248bf34f561e51e8f4fddd2ad8875))
* **ci:** archive native checkout parent provenance ([af4e90b](https://github.com/lightnow-ai/lightnow-proxy/commit/af4e90bfc3e51eeafb6a331d67c66721bb0e1b68))
* **ci:** archive native checkout parent provenance ([#119](https://github.com/lightnow-ai/lightnow-proxy/issues/119)) ([5079007](https://github.com/lightnow-ai/lightnow-proxy/commit/50790075e9d248bf34f561e51e8f4fddd2ad8875))
* **ci:** load inventory plugin through Python module runner ([22fe434](https://github.com/lightnow-ai/lightnow-proxy/commit/22fe434364849b741ef11a13c7de9eca55d159cc))
* **ci:** qualify locked Proxy environments and release resolver ([#120](https://github.com/lightnow-ai/lightnow-proxy/issues/120)) ([7b02657](https://github.com/lightnow-ai/lightnow-proxy/commit/7b0265716eae11615c481a5e72f28b3444f1a3c9))
* **ci:** use installed Jenkins pipeline options ([6992dba](https://github.com/lightnow-ai/lightnow-proxy/commit/6992dbadd07da7b75c6a0ccc522af1f63fe6cdbd))
* default local proxy health config ([7e86405](https://github.com/lightnow-ai/lightnow-proxy/commit/7e8640557ff4e54f6eb09fe11dab84685c48ea0d))
* **deps:** bound Ruff before breaking lint rules ([d322aa6](https://github.com/lightnow-ai/lightnow-proxy/commit/d322aa6e7efde6c870277f17e034035827446aee))
* **deps:** cap MCP SDK before v2 migration ([#22](https://github.com/lightnow-ai/lightnow-proxy/issues/22)) ([729590c](https://github.com/lightnow-ai/lightnow-proxy/commit/729590ce43876533f33dfdb3ed3e7b5dca34c7e4))
* **deps:** update Ruff to 0.16 ([4961e8d](https://github.com/lightnow-ai/lightnow-proxy/commit/4961e8d82b5a1ff2b230abb4ed0130fff45cfbf5))
* **docs:** keep documentation links usable on PyPI ([#92](https://github.com/lightnow-ai/lightnow-proxy/issues/92)) ([c4abe38](https://github.com/lightnow-ai/lightnow-proxy/commit/c4abe3828b623ce80ee8df7a839bbc0ae05834f2))
* **oauth:** bound token response streams before buffering ([ede6dbb](https://github.com/lightnow-ai/lightnow-proxy/commit/ede6dbba495a7dfca7686a3ca2dfaa1f10199bfc))
* preserve profile aliases end to end ([ef642c2](https://github.com/lightnow-ai/lightnow-proxy/commit/ef642c26eebfcbe01fd34359a52738e6f9452100))
* **proxy:** coordinate concurrent managed discovery reports ([#98](https://github.com/lightnow-ai/lightnow-proxy/issues/98)) ([441d9a1](https://github.com/lightnow-ai/lightnow-proxy/commit/441d9a12e949323a2dc6e87e1cac8bdba729738f))
* **proxy:** deliver managed call evidence when short sessions end ([66ee4f4](https://github.com/lightnow-ai/lightnow-proxy/commit/66ee4f43948bfea451ec709e57840c15fe82126f))
* **registry:** advertise uvx package runtime ([#28](https://github.com/lightnow-ai/lightnow-proxy/issues/28)) ([f522891](https://github.com/lightnow-ai/lightnow-proxy/commit/f522891431af3eeac96066f9368a5b40fbdd3e73))
* release cancelled session locks ([7c1dfff](https://github.com/lightnow-ai/lightnow-proxy/commit/7c1dfff2da78622a6baf664d3059409112e1e808))
* **release:** wait for PyPI before publishing Registry metadata ([#91](https://github.com/lightnow-ai/lightnow-proxy/issues/91)) ([100d2c3](https://github.com/lightnow-ai/lightnow-proxy/commit/100d2c365b25d7ef4cefe7c9109c5f2fc334adfa))
* **renovate:** allow checked Python runtime digest refreshes ([#77](https://github.com/lightnow-ai/lightnow-proxy/issues/77)) ([a3f9744](https://github.com/lightnow-ai/lightnow-proxy/commit/a3f974414d54416d2f55816ead4bb36afcc1a91c))
* **renovate:** constrain Python dependency names ([#38](https://github.com/lightnow-ai/lightnow-proxy/issues/38)) ([92aed0d](https://github.com/lightnow-ai/lightnow-proxy/commit/92aed0d09f9d986206ca8bc6a4332d363aa97d94))
* report actionable runtime diagnostics ([4201c66](https://github.com/lightnow-ai/lightnow-proxy/commit/4201c665a971fe1753ad554de8e11f4a58a3b007))
* resolve proxy installer from path ([c8dfb2a](https://github.com/lightnow-ai/lightnow-proxy/commit/c8dfb2a5e5d7fbc5019a417f3c37cfd354855f4a))
* **runtime:** honor disabled profile servers ([8525ce5](https://github.com/lightnow-ai/lightnow-proxy/commit/8525ce50ab380a695a9b6e037738d8f793fecd75))
* **secrets:** resolve exact Vault versions before runtime injection ([3e237ae](https://github.com/lightnow-ai/lightnow-proxy/commit/3e237ae32e0c2d9609340c4071e46f37cdd0ca39))
* **telemetry:** harden argument redaction ([7a13c89](https://github.com/lightnow-ai/lightnow-proxy/commit/7a13c8942c6cecbfaa8f7c2f1cd44bc5506a1a96))
* use resolved profile client configuration ([1728eb6](https://github.com/lightnow-ai/lightnow-proxy/commit/1728eb6fac8e4c6c3a8772884776dcb6ff111027))
* validate profile secret transport ([39ca1f7](https://github.com/lightnow-ai/lightnow-proxy/commit/39ca1f78814bd3af45abcefe1a4dcf4c4f84247b))
* wake managed evidence sender when events arrive ([c5b4226](https://github.com/lightnow-ai/lightnow-proxy/commit/c5b4226f18e2e481bf1b3cdcdf2158df92cdfbaa))


### Performance Improvements

* **proxy:** decouple telemetry and streamline fresh profile resolution ([#88](https://github.com/lightnow-ai/lightnow-proxy/issues/88)) ([132dee0](https://github.com/lightnow-ai/lightnow-proxy/commit/132dee051da6eb6b249a23692eec2dd11c55fc4a))


### Documentation

* add registry badges ([74a8578](https://github.com/lightnow-ai/lightnow-proxy/commit/74a857896bc0a405ce8f013bbbb9cc09a7c34666))
* **devices:** document presence reporting ([d41696f](https://github.com/lightnow-ai/lightnow-proxy/commit/d41696f67c8b25f5729e96cfd455f0aeaaa87319))
* rewrite public proxy setup and architecture guides ([#90](https://github.com/lightnow-ai/lightnow-proxy/issues/90)) ([dde34b0](https://github.com/lightnow-ai/lightnow-proxy/commit/dde34b09362c809ca7c3c8fe1e6230ed15bcd660))

## 2.0.0

- One command, `lightnow`, manages both MCP Gateway and AI Gateway. Use `lightnow proxy run` to start the MCP proxy.
- Connect AI clients and supported browsers to AI Gateway. Manage profiles, routing and connection status from the CLI.
- Platform wheels include the native inspection engine for managed MCP tool calls. See the [installation requirements](README.md#install-lightnow).

## [1.12.3](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.12.2...v1.12.3) (2026-11-12)


### Bug Fixes

* **proxy:** coordinate concurrent managed discovery reports ([#98](https://github.com/lightnow-ai/lightnow-proxy/issues/98)) ([441d9a1](https://github.com/lightnow-ai/lightnow-proxy/commit/441d9a12e949323a2dc6e87e1cac8bdba729738f))
* **proxy:** deliver managed call evidence when short sessions end ([66ee4f4](https://github.com/lightnow-ai/lightnow-proxy/commit/66ee4f43948bfea451ec709e57840c15fe82126f))
* wake managed evidence sender when events arrive ([c5b4226](https://github.com/lightnow-ai/lightnow-proxy/commit/c5b4226f18e2e481bf1b3cdcdf2158df92cdfbaa))

## [1.12.2](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.12.1...v1.12.2) (2026-11-12)


### Bug Fixes

* **docs:** keep documentation links usable on PyPI ([#92](https://github.com/lightnow-ai/lightnow-proxy/issues/92)) ([c4abe38](https://github.com/lightnow-ai/lightnow-proxy/commit/c4abe3828b623ce80ee8df7a839bbc0ae05834f2))

## [1.12.1](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.12.0...v1.12.1) (2026-11-12)


### Bug Fixes

* **release:** wait for PyPI before publishing Registry metadata ([#91](https://github.com/lightnow-ai/lightnow-proxy/issues/91)) ([100d2c3](https://github.com/lightnow-ai/lightnow-proxy/commit/100d2c365b25d7ef4cefe7c9109c5f2fc334adfa))


### Performance Improvements

* **proxy:** decouple telemetry and streamline fresh profile resolution ([#88](https://github.com/lightnow-ai/lightnow-proxy/issues/88)) ([132dee0](https://github.com/lightnow-ai/lightnow-proxy/commit/132dee051da6eb6b249a23692eec2dd11c55fc4a))


### Documentation

* rewrite public proxy setup and architecture guides ([#90](https://github.com/lightnow-ai/lightnow-proxy/issues/90)) ([dde34b0](https://github.com/lightnow-ai/lightnow-proxy/commit/dde34b09362c809ca7c3c8fe1e6230ed15bcd660))

## [1.12.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.11.0...v1.12.0) (2026-11-09)


### Features

* **auth:** support connector private key authentication ([67e5140](https://github.com/lightnow-ai/lightnow-proxy/commit/67e51408a24e511688ecca86f9709d9efcc707ca))
* **oauth:** execute durable Vault token-pair operations ([2bc7d75](https://github.com/lightnow-ai/lightnow-proxy/commit/2bc7d75c8ebad1c8226b41433f6dc175a9d98c52))
* **oauth:** execute durable Vault token-pair operations ([c45d2a0](https://github.com/lightnow-ai/lightnow-proxy/commit/c45d2a076bacaa78063121540c3b31e908669dc3))
* **oauth:** execute durable Vault token-pair operations ([#86](https://github.com/lightnow-ai/lightnow-proxy/issues/86)) ([2bc7d75](https://github.com/lightnow-ai/lightnow-proxy/commit/2bc7d75c8ebad1c8226b41433f6dc175a9d98c52))
* **secrets:** execute deadline-bound private Vault claims ([63480cc](https://github.com/lightnow-ai/lightnow-proxy/commit/63480cc8367f0ab3fcfb32bea543fe12e77a8d69))
* **secrets:** run durable private Vault workers and versioned readers ([a6eea50](https://github.com/lightnow-ai/lightnow-proxy/commit/a6eea50fc48a7048853ca18a94b1472e51c99de3))
* **secrets:** run durable private Vault workers and versioned readers ([#85](https://github.com/lightnow-ai/lightnow-proxy/issues/85)) ([a6eea50](https://github.com/lightnow-ai/lightnow-proxy/commit/a6eea50fc48a7048853ca18a94b1472e51c99de3))
* **secrets:** run durable private Vault workers with versioned readers ([4643a24](https://github.com/lightnow-ai/lightnow-proxy/commit/4643a24c3174e5787bb7b661d5cb90eab50e3fb7))


### Bug Fixes

* **auth:** renew machine tokens before expiry and after rotation ([8e20d77](https://github.com/lightnow-ai/lightnow-proxy/commit/8e20d778c5283a149c3796a7726f9ec8cdff1a06))
* **oauth:** bound token response streams before buffering ([ede6dbb](https://github.com/lightnow-ai/lightnow-proxy/commit/ede6dbba495a7dfca7686a3ca2dfaa1f10199bfc))
* **secrets:** resolve exact Vault versions before runtime injection ([3e237ae](https://github.com/lightnow-ai/lightnow-proxy/commit/3e237ae32e0c2d9609340c4071e46f37cdd0ca39))

## [1.11.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.10.0...v1.11.0) (2026-10-19)


### Features

* **discovery:** prepare opt-in sanitized setup contributions ([a4acecf](https://github.com/lightnow-ai/lightnow-proxy/commit/a4acecf54ec2ff11ae3726b53305735bd42c72d9))

## [1.10.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.9.1...v1.10.0) (2026-10-19)


### Features

* enforce managed connection runtime and scoped evidence ([074c2ea](https://github.com/lightnow-ai/lightnow-proxy/commit/074c2eac9a3011fc9397f45d477bb34f69e51b02))


### Bug Fixes

* **ci:** use installed Jenkins pipeline options ([6992dba](https://github.com/lightnow-ai/lightnow-proxy/commit/6992dbadd07da7b75c6a0ccc522af1f63fe6cdbd))
* **deps:** bound Ruff before breaking lint rules ([d322aa6](https://github.com/lightnow-ai/lightnow-proxy/commit/d322aa6e7efde6c870277f17e034035827446aee))
* **deps:** update Ruff to 0.16 ([4961e8d](https://github.com/lightnow-ai/lightnow-proxy/commit/4961e8d82b5a1ff2b230abb4ed0130fff45cfbf5))
* **renovate:** allow checked Python runtime digest refreshes ([#77](https://github.com/lightnow-ai/lightnow-proxy/issues/77)) ([a3f9744](https://github.com/lightnow-ai/lightnow-proxy/commit/a3f974414d54416d2f55816ead4bb36afcc1a91c))


### Documentation

* add registry badges ([74a8578](https://github.com/lightnow-ai/lightnow-proxy/commit/74a857896bc0a405ce8f013bbbb9cc09a7c34666))

## [1.9.1](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.9.0...v1.9.1) (2026-08-29)


### Bug Fixes

* **runtime:** honor disabled profile servers ([8525ce5](https://github.com/lightnow-ai/lightnow-proxy/commit/8525ce50ab380a695a9b6e037738d8f793fecd75))

## [1.9.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.8.0...v1.9.0) (2026-08-28)


### Features

* **runtime:** materialize managed profile files ([#49](https://github.com/lightnow-ai/lightnow-proxy/issues/49)) ([c8fcbe9](https://github.com/lightnow-ai/lightnow-proxy/commit/c8fcbe9eb1ecf25f5b2576c80a3d39f63aac0ee5))


### Bug Fixes

* **renovate:** constrain Python dependency names ([#38](https://github.com/lightnow-ai/lightnow-proxy/issues/38)) ([92aed0d](https://github.com/lightnow-ai/lightnow-proxy/commit/92aed0d09f9d986206ca8bc6a4332d363aa97d94))

## [1.8.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.7.1...v1.8.0) (2026-08-05)


### Features

* **registry:** present Proxy as secure MCP gateway ([#21](https://github.com/lightnow-ai/lightnow-proxy/issues/21)) ([b431798](https://github.com/lightnow-ai/lightnow-proxy/commit/b431798b71a9b8fcf77aa8dc285fd9cb78fd1ec6))

## [1.7.1](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.7.0...v1.7.1) (2026-08-02)


### Bug Fixes

* **registry:** advertise uvx package runtime ([#28](https://github.com/lightnow-ai/lightnow-proxy/issues/28)) ([f522891](https://github.com/lightnow-ai/lightnow-proxy/commit/f522891431af3eeac96066f9368a5b40fbdd3e73))

## [1.7.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.6.0...v1.7.0) (2026-08-02)


### Features

* **protocol:** support MCP 2026 dual-era routing ([#23](https://github.com/lightnow-ai/lightnow-proxy/issues/23)) ([08cd527](https://github.com/lightnow-ai/lightnow-proxy/commit/08cd52713feca4a2d6251aefb8cbbeebd3cd5103))


### Bug Fixes

* **deps:** cap MCP SDK before v2 migration ([#22](https://github.com/lightnow-ai/lightnow-proxy/issues/22)) ([729590c](https://github.com/lightnow-ai/lightnow-proxy/commit/729590ce43876533f33dfdb3ed3e7b5dca34c7e4))

## [1.6.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.5.0...v1.6.0) (2026-07-18)


### Features

* **#19:** capture sanitized runtime tool arguments ([ccbe870](https://github.com/lightnow-ai/lightnow-proxy/commit/ccbe870b23ccafb5468bde320096296773960302))
* **telemetry:** capture tool arguments ([437aa1c](https://github.com/lightnow-ai/lightnow-proxy/commit/437aa1c7e6542cb3233706879b4441e2d9e463f6))


### Bug Fixes

* **#18:** leaked CLI session lock during concurrent token refresh ([20008e5](https://github.com/lightnow-ai/lightnow-proxy/commit/20008e5d45e9527882b9bfaf7566bf29f360f7df))
* **auth:** make session lock cleanup cancellation-safe ([c0d9596](https://github.com/lightnow-ai/lightnow-proxy/commit/c0d95962d932f76509520446e90962ed614ac20f))
* **auth:** prevent leaked CLI session refresh locks ([3ddafc3](https://github.com/lightnow-ai/lightnow-proxy/commit/3ddafc349e8a7b007a6c4fe6e11f8a2d913fb4b3))
* **telemetry:** harden argument redaction ([7a13c89](https://github.com/lightnow-ai/lightnow-proxy/commit/7a13c8942c6cecbfaa8f7c2f1cd44bc5506a1a96))

## [1.5.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.4.2...v1.5.0) (2026-07-17)


### Features

* **#15:** report update status ([89f3289](https://github.com/lightnow-ai/lightnow-proxy/commit/89f32898aece5f5040d1895b54f68c5cd42b292c))
* report update status ([6577e29](https://github.com/lightnow-ai/lightnow-proxy/commit/6577e2909c252bbd4eb1000649ce1043a85f379e))


### Bug Fixes

* resolve proxy installer from path ([c8dfb2a](https://github.com/lightnow-ai/lightnow-proxy/commit/c8dfb2a5e5d7fbc5019a417f3c37cfd354855f4a))

## [1.4.2](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.4.1...v1.4.2) (2026-07-17)


### Bug Fixes

* **#13:** clear runtime diagnostics ([3751a62](https://github.com/lightnow-ai/lightnow-proxy/commit/3751a62050dfee7fffcf943bfce4c9487c9c269a))
* release cancelled session locks ([7c1dfff](https://github.com/lightnow-ai/lightnow-proxy/commit/7c1dfff2da78622a6baf664d3059409112e1e808))
* report actionable runtime diagnostics ([4201c66](https://github.com/lightnow-ai/lightnow-proxy/commit/4201c665a971fe1753ad554de8e11f4a58a3b007))

## [1.4.1](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.4.0...v1.4.1) (2026-07-17)


### Bug Fixes

* **#11:** use resolved profile client configuration ([cb43612](https://github.com/lightnow-ai/lightnow-proxy/commit/cb436122a34e5a0bcf1234f58f5aa81640d014a9))
* preserve profile aliases end to end ([ef642c2](https://github.com/lightnow-ai/lightnow-proxy/commit/ef642c26eebfcbe01fd34359a52738e6f9452100))
* use resolved profile client configuration ([1728eb6](https://github.com/lightnow-ai/lightnow-proxy/commit/1728eb6fac8e4c6c3a8772884776dcb6ff111027))
* validate profile secret transport ([39ca1f7](https://github.com/lightnow-ai/lightnow-proxy/commit/39ca1f78814bd3af45abcefe1a4dcf4c4f84247b))

## [1.4.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.3.0...v1.4.0) (2026-07-15)


### Features

* **#6:** bind proxy connections to named sessions ([ef20735](https://github.com/lightnow-ai/lightnow-proxy/commit/ef20735036676049df3bf30be5440081401d1c40))
* **#8:** device control plane ([b1c6b49](https://github.com/lightnow-ai/lightnow-proxy/commit/b1c6b49d8fac86202d0c83e2d85a65b259b88ccf))
* bind proxy connections to named sessions ([25f8785](https://github.com/lightnow-ai/lightnow-proxy/commit/25f8785a711d47cc013086ba7c69722b300059fe))
* **devices:** report local proxy presence ([fa85d44](https://github.com/lightnow-ai/lightnow-proxy/commit/fa85d44f89a7ae813a8cf5010a04d184b1ebbfc7))


### Bug Fixes

* acquire session lock asynchronously ([1222eb7](https://github.com/lightnow-ai/lightnow-proxy/commit/1222eb7db0a884e77cf8e95fe8fcca4e26737e15))


### Documentation

* **devices:** document presence reporting ([d41696f](https://github.com/lightnow-ai/lightnow-proxy/commit/d41696f67c8b25f5729e96cfd455f0aeaaa87319))

## [1.3.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.2.0...v1.3.0) (2026-07-12)


### Features

* **#5:** resolve Vault bindings locally ([bcbb7b9](https://github.com/lightnow-ai/lightnow-proxy/commit/bcbb7b9e330fc73af861937b2e3ccc3a8fb01687))
* report proxy health failure details ([d078020](https://github.com/lightnow-ai/lightnow-proxy/commit/d078020416abeecbf470f4ee41dd798fcf76c97b))
* **secrets:** resolve Vault bindings locally ([1e78135](https://github.com/lightnow-ai/lightnow-proxy/commit/1e78135ecb1b889f76507eca878b30b5fa3fdcad))


### Bug Fixes

* default local proxy health config ([7e86405](https://github.com/lightnow-ai/lightnow-proxy/commit/7e8640557ff4e54f6eb09fe11dab84685c48ea0d))

## [1.2.0](https://github.com/lightnow-ai/lightnow-proxy/compare/v1.1.0...v1.2.0) (2026-07-06)


### Features

* **#1:** Prepare official MCP registry listing ([c32c16e](https://github.com/lightnow-ai/lightnow-proxy/commit/c32c16e7ef7a85baf5fa3eeca52c82fd8e2ad017))

## Changelog

All notable changes to the LightNow Local Proxy are documented here.

This project follows semantic versioning.
