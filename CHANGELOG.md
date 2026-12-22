# Changelog

## [1.23.1](https://github.com/DiamondLightSource/blueapi/compare/1.23.0...1.23.1) (2026-12-22)


### Bug Fixes

* Improve generic_bounds to check full type hierarchy ([#1847](https://github.com/DiamondLightSource/blueapi/issues/1847)) ([62c2883](https://github.com/DiamondLightSource/blueapi/commit/62c2883292dbab4d100da21437fe0b8ade7377ca))


### CI

* scope release-please app token to this repository ([#1835](https://github.com/DiamondLightSource/blueapi/issues/1835)) ([6b33440](https://github.com/DiamondLightSource/blueapi/commit/6b33440f2a086bcb74bff70f7c1b9ba5db9dbcd6))


### Miscellaneous

* **deps:** update actions/create-github-app-token action to v3.5.0 ([#1851](https://github.com/DiamondLightSource/blueapi/issues/1851)) ([b9c71e7](https://github.com/DiamondLightSource/blueapi/commit/b9c71e7740e40863daa7f6fb2d0e8c00b8b690d3))
* **deps:** update dependency docutils to v0.23.1 [security] ([#1854](https://github.com/DiamondLightSource/blueapi/issues/1854)) ([e27cfdf](https://github.com/DiamondLightSource/blueapi/commit/e27cfdf1a3ba44388e95755f9d1b8ee036071ead))
* **deps:** update ghcr.io/astral-sh/uv docker tag to v0.14 ([#1849](https://github.com/DiamondLightSource/blueapi/issues/1849)) ([791839d](https://github.com/DiamondLightSource/blueapi/commit/791839df91b6894bc483bdc4523d27cdb3810228))
* **deps:** update googleapis/release-please-action action to v5.0.4 ([#1837](https://github.com/DiamondLightSource/blueapi/issues/1837)) ([709c55f](https://github.com/DiamondLightSource/blueapi/commit/709c55f24125d5426554753d3c789120bf5c630b))
* **deps:** update pre-commit hook astral-sh/ruff-pre-commit to v0.17.8 ([#1848](https://github.com/DiamondLightSource/blueapi/issues/1848)) ([16c1456](https://github.com/DiamondLightSource/blueapi/commit/16c14565732770d3ad68d3a69532578bfda11265))
* **deps:** update pre-commit hook astral-sh/uv-pre-commit to v0.14.0 ([#1843](https://github.com/DiamondLightSource/blueapi/issues/1843)) ([59e2947](https://github.com/DiamondLightSource/blueapi/commit/59e2947b0f01771ced3f41f6b6abc5db7319b397))
* **deps:** update pre-commit hook norwoodj/helm-docs to v1.16.1 ([#1844](https://github.com/DiamondLightSource/blueapi/issues/1844)) ([7284992](https://github.com/DiamondLightSource/blueapi/commit/7284992893cddec89932350366d95b74e4055d66))

## [1.23.0](https://github.com/DiamondLightSource/blueapi/compare/1.22.0...1.23.0) (2026-12-17)


### Features

* adding parent and children to the deviceref  ([#1779](https://github.com/DiamondLightSource/blueapi/issues/1779)) ([f4ba594](https://github.com/DiamondLightSource/blueapi/commit/f4ba5948ad5b4bf4ebfcc97e1431e609d7b3c9e7))
* Allow keepAlive for numtracker connections ([#1790](https://github.com/DiamondLightSource/blueapi/issues/1790)) ([0117608](https://github.com/DiamondLightSource/blueapi/commit/0117608d42cb05207139503fab452566abbc5b6b))
* Register child devices as top level devices ([#1739](https://github.com/DiamondLightSource/blueapi/issues/1739)) ([5884bfd](https://github.com/DiamondLightSource/blueapi/commit/5884bfdc66184511c9ef57db229d3368cfcb5500))
* **scratch:** add uv lock file ([#1742](https://github.com/DiamondLightSource/blueapi/issues/1742)) ([04616b7](https://github.com/DiamondLightSource/blueapi/commit/04616b750fb05da5c5bec7ca5202ec51000e45c5))
* store device child tree in BlueapiDevice ([#1766](https://github.com/DiamondLightSource/blueapi/issues/1766)) ([339f4c2](https://github.com/DiamondLightSource/blueapi/commit/339f4c2bbad6d329014a01651ec3b084cc69136c))
* use precommit config for prek ([#1793](https://github.com/DiamondLightSource/blueapi/issues/1793)) ([af3eebb](https://github.com/DiamondLightSource/blueapi/commit/af3eebbd3a3e4e84599bee165e39d3739603c3a8))


### Bug Fixes

* add Any to is_compatible_args ([#1807](https://github.com/DiamondLightSource/blueapi/issues/1807)) ([70188bc](https://github.com/DiamondLightSource/blueapi/commit/70188bc167883041bae752c94fc2f8bba818d40a))
* Ignore missing task ID when removing from _pending ([#1735](https://github.com/DiamondLightSource/blueapi/issues/1735)) ([065ce78](https://github.com/DiamondLightSource/blueapi/commit/065ce7858cf016742d115e630f71d866942eae30))
* Move docs redirect to the open_router ([#1756](https://github.com/DiamondLightSource/blueapi/issues/1756)) ([9a86cd2](https://github.com/DiamondLightSource/blueapi/commit/9a86cd2407c17e1b763283d0a9c23249b4382d5b))
* move PR template to correct place ([#1792](https://github.com/DiamondLightSource/blueapi/issues/1792)) ([362059a](https://github.com/DiamondLightSource/blueapi/commit/362059a2996e789e5ecf1c4ee29d72c038354a9c))


### Documentation

* Add an LLM/genAI policy to CONTRIBUTING.md ([#1777](https://github.com/DiamondLightSource/blueapi/issues/1777)) ([49d96a9](https://github.com/DiamondLightSource/blueapi/commit/49d96a970435928bc90a12d1383b4596a1edba3d))
* Reformat CONTRIBUTING.md ([#1780](https://github.com/DiamondLightSource/blueapi/issues/1780)) ([5a9e840](https://github.com/DiamondLightSource/blueapi/commit/5a9e840e2befc081c8a57f11e25c123a305ac52e))
* Update contribution guidelines ([#1767](https://github.com/DiamondLightSource/blueapi/issues/1767)) ([89fda25](https://github.com/DiamondLightSource/blueapi/commit/89fda25f05cff3786a70b87c353f43b2cffe171d))


### Code Refactoring

* allow any token retriever in the rest client ([#1553](https://github.com/DiamondLightSource/blueapi/issues/1553)) ([b7c8cac](https://github.com/DiamondLightSource/blueapi/commit/b7c8cacf723591627eab9b85e7740842352b82b8))
* Combine plans and plan_functions  ([#1743](https://github.com/DiamondLightSource/blueapi/issues/1743)) ([f0c530c](https://github.com/DiamondLightSource/blueapi/commit/f0c530cef88f1b47895998f3dfe09e0ccacd730d))
* Extract constant for config path in justfile ([#1751](https://github.com/DiamondLightSource/blueapi/issues/1751)) ([4701980](https://github.com/DiamondLightSource/blueapi/commit/4701980c973650b546b6d68dcfad2d9c668b6924))
* make client almost client again ([#1666](https://github.com/DiamondLightSource/blueapi/issues/1666)) ([7cf9bd8](https://github.com/DiamondLightSource/blueapi/commit/7cf9bd8a7e8e4255e8e50c6466018481721d44b7))
* remove correlation dead code ([#1763](https://github.com/DiamondLightSource/blueapi/issues/1763)) ([01acea3](https://github.com/DiamondLightSource/blueapi/commit/01acea32ba0625e6af3ee577fdd69c78b849a198)), closes [#661](https://github.com/DiamondLightSource/blueapi/issues/661)
* replace tomlkit with stdlib tomllib ([#1664](https://github.com/DiamondLightSource/blueapi/issues/1664)) ([1908cff](https://github.com/DiamondLightSource/blueapi/commit/1908cff27e78d644c6498360eeeaec70e0ec7ba2)), closes [#1746](https://github.com/DiamondLightSource/blueapi/issues/1746)
* Wrap Devices in BlueapiDevice ([#1744](https://github.com/DiamondLightSource/blueapi/issues/1744)) ([a4ce435](https://github.com/DiamondLightSource/blueapi/commit/a4ce435d4e4db241978e30657a8d5627258584d4))


### CI

* Add CodeRabbit configuration ([#1811](https://github.com/DiamondLightSource/blueapi/issues/1811)) ([fe8c82d](https://github.com/DiamondLightSource/blueapi/commit/fe8c82d1dc5bbc589ae25d58890e899c00c83b06))
* add dx commit type ([#1794](https://github.com/DiamondLightSource/blueapi/issues/1794)) ([b92b3e0](https://github.com/DiamondLightSource/blueapi/commit/b92b3e00c4a7c8f9f1db254b0ba1a04ea03f7f2b))
* Add release please ([#1765](https://github.com/DiamondLightSource/blueapi/issues/1765)) ([7ce6935](https://github.com/DiamondLightSource/blueapi/commit/7ce693524b8ebfa2306202e0765ca77686e02e79))
* Disable coderabbitai comment saying it's not commenting ([#1821](https://github.com/DiamondLightSource/blueapi/issues/1821)) ([98be7c4](https://github.com/DiamondLightSource/blueapi/commit/98be7c415b53b54880fba903a224b7d5e3770bf5))
* Update ruff version used in prek ([#1778](https://github.com/DiamondLightSource/blueapi/issues/1778)) ([41a3d57](https://github.com/DiamondLightSource/blueapi/commit/41a3d57303b944981ff3349fc883dc6b7fd16c8a))
* use client-id instead of app-id ([#1810](https://github.com/DiamondLightSource/blueapi/issues/1810)) ([a6d4a99](https://github.com/DiamondLightSource/blueapi/commit/a6d4a992820319ea66b5ce1164f5092e7ba1b21e))


### Miscellaneous

* Add 'listen' task to justfile ([#1750](https://github.com/DiamondLightSource/blueapi/issues/1750)) ([b8c1dc0](https://github.com/DiamondLightSource/blueapi/commit/b8c1dc00b8a76eb5ce0e5c95390249f88819dae6))
* add blueapi version to metadata ([#1822](https://github.com/DiamondLightSource/blueapi/issues/1822)) ([c10eeb8](https://github.com/DiamondLightSource/blueapi/commit/c10eeb85bc9045c4b5f3fa3dae4fb859f0a9279b))
* **deps:** Remove support for python 3.11 and 3.12 ([#1787](https://github.com/DiamondLightSource/blueapi/issues/1787)) ([c2f6911](https://github.com/DiamondLightSource/blueapi/commit/c2f6911f2e74150332bb7f35036d2aec7cd6d67b))
* **deps:** update actions/create-github-app-token action to v3.4.0 ([#1798](https://github.com/DiamondLightSource/blueapi/issues/1798)) ([d6ae5b0](https://github.com/DiamondLightSource/blueapi/commit/d6ae5b0e1818e1984089d43baa20d92c8f8d22f3))
* **deps:** update asyncapi/cli action to v6.3.1 ([#1745](https://github.com/DiamondLightSource/blueapi/issues/1745)) ([5424f13](https://github.com/DiamondLightSource/blueapi/commit/5424f13ef59f1770ac803ed3ca5fb2b41a34c5b3))
* **deps:** update azure/setup-helm digest to 2f5e7bc ([#1747](https://github.com/DiamondLightSource/blueapi/issues/1747)) ([4bb49a9](https://github.com/DiamondLightSource/blueapi/commit/4bb49a930f4907391ba7f71a2c05138ce3a0ce1e))
* **deps:** update dependency dnspython to v2.9.2 [security] ([#1761](https://github.com/DiamondLightSource/blueapi/issues/1761)) ([59f8fea](https://github.com/DiamondLightSource/blueapi/commit/59f8fea0f4af5ad2365bf5e851c32b693485ad58))
* **deps:** update dependency opentelemetry-api to v1.45.2 [security] ([#1762](https://github.com/DiamondLightSource/blueapi/issues/1762)) ([6ad2c10](https://github.com/DiamondLightSource/blueapi/commit/6ad2c1040067e982179ceb5c94593d9a37d1e411))
* **deps:** update googleapis/release-please-action action to v5.0.1 ([#1827](https://github.com/DiamondLightSource/blueapi/issues/1827)) ([3bbd9c1](https://github.com/DiamondLightSource/blueapi/commit/3bbd9c138eb2839f76da92854638f31199690019))
* **deps:** update googleapis/release-please-action action to v5.0.2 ([#1828](https://github.com/DiamondLightSource/blueapi/issues/1828)) ([2727d51](https://github.com/DiamondLightSource/blueapi/commit/2727d511a81401aaea9efba455df2f3a6f4198bd))
* **deps:** update pre-commit hook astral-sh/ruff-pre-commit to v0.17.6 ([#1799](https://github.com/DiamondLightSource/blueapi/issues/1799)) ([74b512f](https://github.com/DiamondLightSource/blueapi/commit/74b512fc5a96e6b4f9bfc47c43f81213e735ec0c))
* **deps:** update pre-commit hook astral-sh/ruff-pre-commit to v0.17.7 ([#1830](https://github.com/DiamondLightSource/blueapi/issues/1830)) ([b6df48c](https://github.com/DiamondLightSource/blueapi/commit/b6df48c659cec12af7b8913d2173530a5fe78ac8))
* **deps:** update pre-commit hook astral-sh/uv-pre-commit to v0.13.10 ([#1813](https://github.com/DiamondLightSource/blueapi/issues/1813)) ([ddbd694](https://github.com/DiamondLightSource/blueapi/commit/ddbd694714ddf4523fc8079caa7d27402bfa1d21))
* **deps:** update pre-commit hook astral-sh/uv-pre-commit to v0.13.12 ([#1823](https://github.com/DiamondLightSource/blueapi/issues/1823)) ([09f01b5](https://github.com/DiamondLightSource/blueapi/commit/09f01b5d4babe1ded5b2de44e65dddcad5f27ac3))
* **deps:** update pre-commit hook astral-sh/uv-pre-commit to v0.13.15 ([#1824](https://github.com/DiamondLightSource/blueapi/issues/1824)) ([21fa1fd](https://github.com/DiamondLightSource/blueapi/commit/21fa1fddc581effed065fb35c777a0f65d12c1ce))
* **deps:** update pre-commit hook astral-sh/uv-pre-commit to v0.13.9 ([#1800](https://github.com/DiamondLightSource/blueapi/issues/1800)) ([482279d](https://github.com/DiamondLightSource/blueapi/commit/482279ddb55e19fd8a53402d786dcba82299e3ea))
* **deps:** update pre-commit hook norwoodj/helm-docs to v1.15.1 ([#1820](https://github.com/DiamondLightSource/blueapi/issues/1820)) ([8de6657](https://github.com/DiamondLightSource/blueapi/commit/8de665794822b0428a069dc1427b676ce84993aa))
* fix typos ([#1789](https://github.com/DiamondLightSource/blueapi/issues/1789)) ([02eb95b](https://github.com/DiamondLightSource/blueapi/commit/02eb95beac9773cf4e0a42f1e2f2c9a110feeb25))
* Increase the default ephemeral storage request ([#1759](https://github.com/DiamondLightSource/blueapi/issues/1759)) ([71de222](https://github.com/DiamondLightSource/blueapi/commit/71de222d422fafd8b84044a798886d300138c6a6)), closes [#1626](https://github.com/DiamondLightSource/blueapi/issues/1626)
* Nexus for diamond testing ([#1758](https://github.com/DiamondLightSource/blueapi/issues/1758)) ([1e761f9](https://github.com/DiamondLightSource/blueapi/commit/1e761f9080170c7975940be13c3d0eb7033a8783))
* Update client to use versioned API ([#1512](https://github.com/DiamondLightSource/blueapi/issues/1512)) ([fe7601f](https://github.com/DiamondLightSource/blueapi/commit/fe7601fbdc80ca88190d984f1573cfab053e12b5))
* update helm-values-schema ([#1791](https://github.com/DiamondLightSource/blueapi/issues/1791)) ([cabe0dc](https://github.com/DiamondLightSource/blueapi/commit/cabe0dc01dc380928d8194bc36f63e560854ff6f))
* Update to copier 5.6.0 ([#1795](https://github.com/DiamondLightSource/blueapi/issues/1795)) ([32e1cf1](https://github.com/DiamondLightSource/blueapi/commit/32e1cf10f128cc770f3fc7dcb75bad319b860350))
