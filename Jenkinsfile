pipeline {
    agent none
    options {
        disableConcurrentBuilds()
        timeout(time: 20, unit: 'MINUTES')
    }
    stages {
        stage('Validate') {
            agent { label 'build-agent' }
            stages {
                stage('Prepare validation image') {
                    steps {
                        script {
                            def checkout = sh(script: "git show --no-patch --format='%H %P' HEAD", returnStdout: true).trim().tokenize()
                            def job = env.JOB_NAME.tokenize('/')
                            dir("${pwd(tmp: true)}/checkout-source-v1") {
                                try {
                                    writeJSON file: 'checkout-source-v1.json', json: [
                                        schemaVersion: 1,
                                        repository: "${job[0]}/${job[1]}",
                                        jobFullName: env.JOB_NAME,
                                        buildNumber: env.BUILD_NUMBER.toInteger(),
                                        revision: checkout.first(),
                                        parents: checkout.drop(1),
                                    ]
                                    archiveArtifacts artifacts: 'checkout-source-v1.json', fingerprint: true
                                } finally {
                                    deleteDir()
                                }
                            }
                            env.VALIDATION_IMAGE = "lightnow-proxy:ci-${env.BUILD_TAG.replaceAll(/[^A-Za-z0-9_.-]/, '-').take(96)}"
                        }
                    }
                }
                stage('Build client validation image') {
                    steps {
                        sh 'docker build -t "${VALIDATION_IMAGE}" .'
                    }
                }
                stage('Client smoke') {
                    steps {
                        sh 'docker run --rm "${VALIDATION_IMAGE}" lightnow proxy run --help'
                    }
                }
            }
            post {
                always {
                    script {
                        if (env.VALIDATION_IMAGE) {
                            sh 'docker image rm "${VALIDATION_IMAGE}" >/dev/null 2>&1 || true'
                        }
                    }
                }
            }
        }
    }
}
