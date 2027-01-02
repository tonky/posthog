import { HogFunctionTemplate, NativeTemplate } from '../types'
import { template as nativeWebhookTemplate } from './_destinations/native_webhook/webhook.template'

export const NATIVE_HOG_FUNCTIONS: (HogFunctionTemplate & NativeTemplate)[] = [nativeWebhookTemplate].map((plugin) => ({
    ...plugin,
    code_language: 'javascript',
    code: 'return event;',
    inputs_schema: [
        ...plugin.inputs_schema,
        {
            key: 'debug_mode',
            label: 'Debug Mode',
            type: 'boolean',
            description: 'Will log configuration and request details',
            default: false,
        },
    ],
}))

export const NATIVE_HOG_FUNCTIONS_BY_ID = NATIVE_HOG_FUNCTIONS.reduce(
    (acc, plugin) => {
        acc[plugin.id] = plugin
        return acc
    },
    {} as Record<string, NativeTemplate>
)
