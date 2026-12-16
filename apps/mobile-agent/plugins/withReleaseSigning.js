const { withAppBuildGradle } = require('expo/config-plugins');

// Keep the signing policy when Expo regenerates the native project.
module.exports = function withReleaseSigning(config) {
  return withAppBuildGradle(config, (mod) => {
    const gradle = mod.modResults;
    const script = 'apply from: file("../../plugins/android-release.gradle")';
    const release = /(\brelease\s*\{\s*(?:\/\/[^\n]*\s*)*)signingConfig\s+signingConfigs\.debug\b/;
    if (gradle.language !== 'groovy' || (!gradle.contents.includes(script) && !release.test(gradle.contents))) {
      throw new Error('Android 构建模板已变化，请核对 Release 签名配置。');
    }
    gradle.contents = gradle.contents.replace(release, 'release {');
    if (!gradle.contents.includes(script)) {
      gradle.contents = gradle.contents.trimEnd() + '\n\n' + script + '\n';
    }
    return mod;
  });
};
